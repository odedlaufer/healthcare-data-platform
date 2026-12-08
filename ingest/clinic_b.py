"""Clinic B's registry extract: landed, validated and loaded into raw_phi (FR-ING6).

Clinic B sends a full CSV extract of its patient registry each night. ``land`` puts the local
extract (what `make clinic-b` generates) into the landing zone the way a nightly drop would
arrive, with the same layout as a Bulk Data run:

    clinic_b/extract/<run id>/patients.csv    (SHA-256 and row count as object metadata)
    clinic_b/extract/<run id>/manifest.json
    clinic_b/extract/<run id>/_SUCCESS        (written last: the drop is complete)

The ground truth written next to the extract is never landed: it stays outside the pipeline.

``load`` reads the newest complete drop, checks it against its manifest and validates every row
against the extract's contract (``COLUMNS`` and the rules in ``validate_row``). Values are
kept as the clinic wrote them (upper case, digits-only phones); standardising them is
FR-MPI1's job. Only the date of birth is parsed, from the clinic's MM/DD/YYYY. Valid rows
replace raw_phi.clinic_b_patient and invalid ones raw_phi.clinic_b_quarantine, with the rule
that failed, in one transaction as the engineer role. Resource accounting records rows in the
file, loaded and quarantined in ops.resource_accounting, and the load fails unless they
balance. A file whose header is not the contract is refused whole.

Usage (normally through `make clinic-b-land` and `make clinic-b-load`):
    uv run python -m ingest.clinic_b land data/clinic_b/patients.csv
    uv run python -m ingest.clinic_b load [--run RUN]
"""

import argparse
import csv
import hashlib
import io
import json
import re
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import psycopg
from psycopg import sql
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn
from ingest.accounting import Accounting
from ingest.landing import BUCKET, landing_client, list_keys

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

Conn = psycopg.Connection[TupleRow]

SOURCE = "clinic_b"
FILE_NAME = "patients.csv"
ACCOUNTING_TYPE = "clinic_b_patient"
COLUMNS = (
    "mrn",
    "first_name",
    "last_name",
    "dob",
    "sex",
    "street",
    "city",
    "state",
    "zip",
    "phone",
)
SEX_CODES = frozenset({"M", "F", "U"})
_US_DATE = re.compile(r"^(\d{2})/(\d{2})/(\d{4})$")
_ZIP = re.compile(r"^\d{5}(?:-\d{4})?$")
_DIGITS = re.compile(r"^\d+$")


def run_prefix(run: str) -> str:
    return f"{SOURCE}/extract/{run}/"


def new_run_id(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


# Landing -----------------------------------------------------------------------------------


def count_rows(data: bytes) -> int:
    """Data rows of a CSV file: records after the header, so a quoted newline does not add a
    row and a blank line is not one."""
    reader = csv.reader(io.StringIO(data.decode("utf-8"), newline=""))
    next(reader, None)
    return sum(1 for fields in reader if fields)


def land(s3: "S3Client", path: Path, run: str) -> dict[str, Any]:
    """Land the extract as one drop: the file, its manifest, then ``_SUCCESS``."""
    data = path.read_bytes()
    sha256 = hashlib.sha256(data).hexdigest()
    rows = count_rows(data)
    key = run_prefix(run) + FILE_NAME
    s3.put_object(
        Bucket=BUCKET,
        Key=key,
        Body=data,
        ContentType="text/csv",
        Metadata={"sha256": sha256, "rows": str(rows)},
    )
    manifest = {
        "source": SOURCE,
        "run_id": run,
        "files": [{"name": FILE_NAME, "key": key, "rows": rows, "sha256": sha256}],
    }
    s3.put_object(
        Bucket=BUCKET,
        Key=run_prefix(run) + "manifest.json",
        Body=json.dumps(manifest, indent=2).encode(),
        ContentType="application/json",
    )
    s3.put_object(Bucket=BUCKET, Key=run_prefix(run) + "_SUCCESS", Body=b"")
    return manifest


def is_complete(s3: "S3Client", run: str) -> bool:
    marker = run_prefix(run) + "_SUCCESS"
    return marker in list_keys(s3, marker)


def latest_run(s3: "S3Client") -> str:
    """The newest drop whose ``_SUCCESS`` marker exists."""
    prefixes = list_keys(s3, f"{SOURCE}/extract/", "/")
    runs = sorted((p.rstrip("/").rsplit("/", 1)[-1] for p in prefixes), reverse=True)
    for run in runs:
        if is_complete(s3, run):
            return run
    raise FileNotFoundError(f"no complete drop in s3://{BUCKET}/{SOURCE}/extract/")


def read_extract(s3: "S3Client", run: str) -> bytes:
    """The drop's extract, checked against its manifest's SHA-256 and row count."""
    if not is_complete(s3, run):
        raise FileNotFoundError(f"drop {run} has no _SUCCESS marker")
    body = s3.get_object(Bucket=BUCKET, Key=run_prefix(run) + "manifest.json")["Body"]
    entry = next(f for f in json.loads(body.read())["files"] if f["name"] == FILE_NAME)
    data: bytes = s3.get_object(Bucket=BUCKET, Key=entry["key"])["Body"].read()
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError(f"{entry['key']}: SHA-256 differs from the manifest")
    if count_rows(data) != entry["rows"]:
        raise ValueError(f"{entry['key']}: row count differs from the manifest")
    return data


# Validation --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Rejected:
    line_number: int
    mrn: str | None
    rule: str
    detail: str
    fields: list[str]


class InvalidRow(ValueError):  # noqa: N818 - a validation outcome, not a failure
    def __init__(self, rule: str, detail: str) -> None:
        super().__init__(f"{rule}: {detail}")
        self.rule = rule
        self.detail = detail


def parse_us_date(value: str) -> date:
    """MM/DD/YYYY as a date."""
    match = _US_DATE.match(value)
    if not match:
        raise InvalidRow("dob", f"not MM/DD/YYYY: {value!r}")
    month, day, year = (int(part) for part in match.groups())
    try:
        return date(year, month, day)
    except ValueError as error:
        raise InvalidRow("dob", f"not a date: {value!r}") from error


def validate_row(fields: Sequence[str], as_of: date) -> dict[str, Any]:
    """One extract row as table values, or ``InvalidRow`` naming the first rule it breaks.
    Empty optional fields become NULL."""
    if len(fields) != len(COLUMNS):
        raise InvalidRow("field_count", f"{len(fields)} fields, expected {len(COLUMNS)}")
    row = dict(zip(COLUMNS, (field.strip() for field in fields), strict=True))
    if not row["mrn"]:
        raise InvalidRow("missing_mrn", "no MRN")
    if not row["first_name"] or not row["last_name"]:
        raise InvalidRow("missing_name", "first or last name is empty")
    dob = parse_us_date(row["dob"])
    if dob > as_of:
        raise InvalidRow("dob_future", f"{row['dob']} is after {as_of.isoformat()}")
    if row["sex"] not in SEX_CODES:
        raise InvalidRow("sex", f"not M, F or U: {row['sex']!r}")
    if row["zip"] and not _ZIP.match(row["zip"]):
        raise InvalidRow("zip", f"not a ZIP code: {row['zip']!r}")
    if row["phone"] and not _DIGITS.match(row["phone"]):
        raise InvalidRow("phone", f"not digits only: {row['phone']!r}")
    values: dict[str, Any] = {name: value or None for name, value in row.items()}
    values["dob"] = dob
    return values


def validate_extract(
    data: bytes, as_of: date
) -> tuple[list[tuple[int, dict[str, Any]]], list[Rejected]]:
    """Valid rows (with their line number) and rejected rows of an extract. A repeated MRN is
    rejected (``duplicate_mrn``) and the first one kept. A header that is not ``COLUMNS``
    refuses the whole file."""
    reader = csv.reader(io.StringIO(data.decode("utf-8"), newline=""))
    header = tuple(next(reader, ()))
    if header != COLUMNS:
        raise ValueError(f"extract header is not the Clinic B contract: {header}")
    valid: list[tuple[int, dict[str, Any]]] = []
    rejected: list[Rejected] = []
    seen: set[str] = set()
    for fields in reader:
        if not fields:  # a blank line
            continue
        line = reader.line_num
        mrn = (fields[0].strip() or None) if fields else None
        try:
            values = validate_row(fields, as_of)
        except InvalidRow as error:
            rejected.append(Rejected(line, mrn, error.rule, error.detail, list(fields)))
            continue
        if values["mrn"] in seen:
            rejected.append(Rejected(line, mrn, "duplicate_mrn", "MRN already loaded", fields))
            continue
        seen.add(values["mrn"])
        valid.append((line, values))
    return valid, rejected


# Loading -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LoadSummary:
    run: str
    file_rows: int
    loaded: int
    quarantined_by_rule: dict[str, int]


def run_date(run: str) -> date:
    """The drop's date, from its run id: no date of birth may be later."""
    return datetime.strptime(run, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC).date()


def _copy_rows(conn: Conn, run: str, rows: Iterable[tuple[int, dict[str, Any]]]) -> None:
    statement = sql.SQL("COPY raw_phi.clinic_b_patient ({}) FROM STDIN").format(
        sql.SQL(", ").join(map(sql.Identifier, [*COLUMNS, "line_number", "run_id"]))
    )
    with conn.cursor() as cur, cur.copy(statement) as copy:
        for line, values in rows:
            copy.write_row([*(values[name] for name in COLUMNS), line, run])


def _copy_rejected(conn: Conn, run: str, rejected: Iterable[Rejected]) -> None:
    with (
        conn.cursor() as cur,
        cur.copy(
            "COPY raw_phi.clinic_b_quarantine"
            " (run_id, line_number, mrn, rule, detail, fields) FROM STDIN"
        ) as copy,
    ):
        for item in rejected:
            fields = json.dumps(item.fields).replace("\\u0000", "")  # jsonb cannot hold NUL
            copy.write_row([run, item.line_number, item.mrn, item.rule, item.detail, fields])


def load(conn: Conn, data: bytes, run: str) -> LoadSummary:
    """Replace Clinic B's rows with the drop, inside the caller's transaction."""
    valid, rejected = validate_extract(data, run_date(run))
    file_rows = len(valid) + len(rejected)

    conn.execute("SET LOCAL ROLE engineer")
    conn.execute("TRUNCATE raw_phi.clinic_b_patient, raw_phi.clinic_b_quarantine")
    _copy_rows(conn, run, valid)
    _copy_rejected(conn, run, rejected)
    counts = conn.execute(
        "SELECT (SELECT count(*) FROM raw_phi.clinic_b_patient WHERE run_id = %(run)s),"
        " (SELECT count(*) FROM raw_phi.clinic_b_quarantine WHERE run_id = %(run)s)",
        {"run": run},
    ).fetchone()
    loaded, quarantined = (int(counts[0]), int(counts[1])) if counts else (0, 0)
    accounting = Accounting(ACCOUNTING_TYPE, file_rows, loaded, quarantined)
    conn.execute(
        "DELETE FROM ops.resource_accounting WHERE source = %s AND run_id = %s", (SOURCE, run)
    )
    conn.execute(
        "INSERT INTO ops.resource_accounting (source, run_id, resource_type, exported_lines,"
        " raw_rows, quarantined_rows) VALUES (%s, %s, %s, %s, %s, %s)",
        (SOURCE, run, ACCOUNTING_TYPE, file_rows, loaded, quarantined),
    )
    conn.execute("RESET ROLE")
    if not accounting.matched:
        raise RuntimeError(f"DQ-03: Clinic B accounting does not balance: {accounting}")
    by_rule: dict[str, int] = {}
    for item in rejected:
        by_rule[item.rule] = by_rule.get(item.rule, 0) + 1
    return LoadSummary(run, file_rows, loaded, dict(sorted(by_rule.items())))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    land_command = commands.add_parser("land", help="land a local extract as a nightly drop")
    land_command.add_argument("path", type=Path, help="the extract, data/clinic_b/patients.csv")
    load_command = commands.add_parser("load", help="load the newest complete drop")
    load_command.add_argument("--run", default=None, help="run id; omit for the newest")
    args = parser.parse_args(argv)

    s3 = landing_client()
    if args.command == "land":
        manifest = land(s3, args.path, new_run_id())
        print(json.dumps(manifest, indent=2))
        return 0
    run = args.run or latest_run(s3)
    data = read_extract(s3, run)
    with psycopg.connect(warehouse_dsn()) as conn:
        summary = load(conn, data, run)
    print(
        json.dumps(
            {
                "run": summary.run,
                "file_rows": summary.file_rows,
                "loaded": summary.loaded,
                "quarantined": sum(summary.quarantined_by_rule.values()),
                "quarantined_by_rule": summary.quarantined_by_rule,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
