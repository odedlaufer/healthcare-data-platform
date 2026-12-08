"""Load a landed FHIR source into the raw_phi.fhir_* tables (FR-ING3, FR-ING4).

Two kinds of source are landed:

- A Bulk Data run (Hospital A), read from its manifest (``<source>/bulk/<run id>/manifest.json``,
  see ingest.bulk_export) and only once its ``_SUCCESS`` marker exists.
- A published release (the MIMIC-IV demo, see sources.mimic), stored as published under
  ``mimic_iv_demo/v<release>/``. Its manifest is built from the landed files: the resource type
  from each file's name, the SHA-256 from its object metadata; the lines exported are the lines
  of the published files.

The source must include every expected resource type (DQ-01). Every landed file is checked
against its SHA-256 (and line count, when the export recorded it), flattened into a typed
Polars frame (ingest.flatten) and copied into its resource type's table, or into
raw_phi.fhir_other_resource for a type without typed columns; a line that cannot be flattened,
or repeats an id, is quarantined instead. Post-load rules then quarantine orphans and
impossible dates, and resource accounting must balance (ingest.accounting, DQ-03 to DQ-05).

A full run replaces the source's raw and quarantined rows in one transaction, as the engineer
role that owns the tables, so readers see the previous run or the new one and never a mix.
Incremental runs (``_since``) are refused here: their upsert is FR-ING5.

Usage (normally through `make fhir-flatten` and `make mimic-flatten`):
    uv run python -m ingest.raw_load --source hospital_a [--run 20261201T074301Z]
    uv run python -m ingest.raw_load --source mimic [--run 2.1.0]
"""

import argparse
import gzip
import hashlib
import io
import json
import re
import sys
import time
from collections import Counter
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from itertools import batched
from typing import TYPE_CHECKING, Any

import polars as pl
import psycopg
from psycopg import sql
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn
from ingest.accounting import Rejected, apply_rules, copy_rejected, record_accounting
from ingest.flatten import (
    OTHER_TABLE,
    SPECS,
    RejectedResourceError,
    TableSpec,
    flatten_line,
    spec_for,
    to_copy_csv,
    to_frame,
)
from ingest.landing import BUCKET, landing_client, list_keys

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

Conn = psycopg.Connection[TupleRow]


MIMIC_PREFIX = "mimic_iv_demo/v{release}/"
# Resource types a published file name can start with (after "Mimic"), longest match first.
RELEASE_TYPES = sorted(
    {
        *SPECS,
        "Location",
        "Medication",
        "MedicationAdministration",
        "MedicationDispense",
        "MedicationStatement",
        "Organization",
        "Specimen",
    },
    key=len,
    reverse=True,
)
_RELEASE_FILE = re.compile(r"^Mimic([A-Za-z]+)\.ndjson\.gz$")


@dataclass(frozen=True, slots=True)
class Source:
    """A landed FHIR source: a Bulk Data export or a published release."""

    name: str
    kind: str
    expected_types: tuple[str, ...]


SOURCES = {
    "hospital_a": Source("hospital_a", "bulk", tuple(SPECS)),
    # The demo has no Immunization or DocumentReference.
    "mimic": Source(
        "mimic",
        "release",
        ("Patient", "Encounter", "Condition", "Observation", "MedicationRequest", "Procedure"),
    ),
}
DEFAULT_RELEASE = "2.1.0"
# Lines flattened and copied at a time: memory stays flat however large a landed file is
# (MIMIC's chartevents is one file of over 600,000 lines; tasks run in a 2 GB container).
BATCH_LINES = 50_000


@dataclass(frozen=True, slots=True)
class LoadSummary:
    rows_by_type: dict[str, int]
    quarantined_by_rule: dict[str, int]


def run_prefix(source: str, run: str) -> str:
    return f"{source}/bulk/{run}/"


def is_complete(s3: "S3Client", source: str, run: str) -> bool:
    marker = run_prefix(source, run) + "_SUCCESS"
    return marker in list_keys(s3, marker)


def _manifest(s3: "S3Client", source: str, run: str) -> dict[str, Any]:
    body = s3.get_object(Bucket=BUCKET, Key=run_prefix(source, run) + "manifest.json")["Body"]
    manifest: dict[str, Any] = json.loads(body.read())
    return manifest


def latest_run(s3: "S3Client", source: str) -> str:
    """The newest full run of ``source`` whose export finished (has ``_SUCCESS``). Incremental
    runs are skipped: they are loaded by FR-ING5 on top of a full run."""
    runs = sorted(
        (prefix.rstrip("/").rsplit("/", 1)[-1] for prefix in list_keys(s3, f"{source}/bulk/", "/")),
        reverse=True,
    )
    for run in runs:
        if is_complete(s3, source, run) and not _manifest(s3, source, run).get("since"):
            return run
    raise FileNotFoundError(f"no complete full export of {source} in s3://{BUCKET}/{source}/bulk/")


def read_manifest(s3: "S3Client", source: str, run: str) -> dict[str, Any]:
    """The run's manifest, refusing incomplete and incremental runs."""
    if not is_complete(s3, source, run):
        raise FileNotFoundError(f"run {run} of {source} has no _SUCCESS marker")
    manifest = _manifest(s3, source, run)
    if manifest.get("since"):
        raise ValueError(f"run {run} is incremental (_since); its upsert is FR-ING5")
    return manifest


def release_type(name: str) -> str:
    """The resource type of a published file: ``MimicMedicationAdministrationICU.ndjson.gz`` is
    MedicationAdministration, ``MimicObservationLabevents.ndjson.gz`` Observation."""
    match = _RELEASE_FILE.match(name)
    if match:
        for resource_type in RELEASE_TYPES:
            if match.group(1).startswith(resource_type):
                return resource_type
    raise ValueError(f"no resource type in the file name {name}")


def release_manifest(s3: "S3Client", release: str) -> dict[str, Any]:
    """A manifest for a landed release: its files, with type and SHA-256; lines unknown."""
    prefix = MIMIC_PREFIX.format(release=release)
    outputs = []
    for key in sorted(list_keys(s3, prefix)):
        name = key.removeprefix(prefix)
        if not name.endswith(".ndjson.gz"):
            continue
        sha256 = s3.head_object(Bucket=BUCKET, Key=key).get("Metadata", {}).get("sha256")
        if not sha256:
            raise ValueError(f"{key} has no sha256 metadata: land it with `make mimic`")
        outputs.append({"type": release_type(name), "key": key, "lines": None, "sha256": sha256})
    if not outputs:
        raise FileNotFoundError(f"no release {release} in s3://{BUCKET}/{prefix}: run `make mimic`")
    return {"since": None, "outputs": outputs}


def iter_lines(s3: "S3Client", output: dict[str, Any]) -> Iterator[str]:
    """A landed file's NDJSON lines, decompressed as they are read. The compressed file is
    checked against its SHA-256 before the first line; when the manifest has a line count, it
    is checked once the file is exhausted, so a consumer inside a transaction never commits a
    short file. Lines split on newlines only; a last line without one still counts."""
    data = s3.get_object(Bucket=BUCKET, Key=output["key"])["Body"].read()
    if hashlib.sha256(data).hexdigest() != output["sha256"]:
        raise ValueError(f"{output['key']}: SHA-256 differs from the export manifest")
    count = 0
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as raw:
        for line in io.TextIOWrapper(raw, encoding="utf-8", newline="\n"):
            count += 1
            yield line.removesuffix("\n")
    if output["lines"] is not None and count != output["lines"]:
        raise ValueError(f"{output['key']}: {count} lines, manifest says {output['lines']}")


def read_lines(s3: "S3Client", output: dict[str, Any]) -> list[str]:
    """A landed file's lines as a list; see ``iter_lines``."""
    return list(iter_lines(s3, output))


def _resource_id(line: str) -> str | None:
    """The id of a rejected line, when it can still be read."""
    try:
        resource = json.loads(line)
    except json.JSONDecodeError:
        return None
    value = resource.get("id") if isinstance(resource, dict) else None
    return str(value) if value not in (None, "") else None


def flatten_file(
    spec: TableSpec,
    lines: Iterable[str],
    source: str,
    run: str,
    key: str,
    seen: set[str],
    first_line: int = 1,
) -> tuple[pl.DataFrame, list[Rejected]]:
    """Lines of one landed file, from line ``first_line``, as a typed frame plus the rejected
    ones. ``seen`` holds the ids of this type already loaded in the run: a repeated id is
    rejected, the first one kept."""
    rows = []
    rejected = []
    for number, line in enumerate(lines, start=first_line):
        try:
            row = flatten_line(spec, line, source, run)
        except RejectedResourceError as error:
            rejected.append(
                Rejected(
                    spec.resource_type,
                    _resource_id(line),
                    error.rule,
                    error.detail,
                    key,
                    number,
                    line,
                )
            )
            continue
        if row["resource_id"] in seen:
            rejected.append(
                Rejected(
                    spec.resource_type,
                    row["resource_id"],
                    "duplicate_id",
                    "id already loaded in this run",
                    key,
                    number,
                    line,
                )
            )
            continue
        seen.add(row["resource_id"])
        rows.append(row)
    return to_frame(spec, rows), rejected


def _table(spec: TableSpec) -> sql.Identifier:
    return sql.Identifier(*spec.table.split("."))


def copy_frame(conn: Conn, spec: TableSpec, frame: pl.DataFrame) -> None:
    copy_sql = sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT csv)").format(
        _table(spec), sql.SQL(", ").join(map(sql.Identifier, frame.columns))
    )
    with conn.cursor() as cur, cur.copy(copy_sql) as copy:
        copy.write(to_copy_csv(frame))


def load_run(
    conn: Conn,
    s3: "S3Client",
    source: str,
    run: str,
    expected_types: Collection[str] = tuple(SPECS),
) -> LoadSummary:
    """Load a Bulk Data run of ``source``; see ``load_manifest``."""
    return load_manifest(conn, s3, source, run, read_manifest(s3, source, run), expected_types)


def load_manifest(
    conn: Conn,
    s3: "S3Client",
    source: str,
    run: str,
    manifest: dict[str, Any],
    expected_types: Collection[str],
) -> LoadSummary:
    """Replace ``source``'s raw and quarantined rows with the manifest's files, inside the
    caller's transaction, and record its resource accounting."""
    missing = sorted(set(expected_types) - {output["type"] for output in manifest["outputs"]})
    if missing:
        raise RuntimeError(f"DQ-01: the export lists no {', '.join(missing)}")

    conn.execute("SET LOCAL ROLE engineer")
    conn.execute("SET LOCAL TIME ZONE 'UTC'")
    tables = [*(spec.table for spec in SPECS.values()), OTHER_TABLE]
    for table in tables:
        conn.execute(
            sql.SQL("DELETE FROM {} WHERE source = %s").format(sql.Identifier(*table.split("."))),
            (source,),
        )
    conn.execute("DELETE FROM raw_phi.fhir_quarantine WHERE source = %s", (source,))

    exported = Counter[str]()
    quarantined = Counter[str]()
    seen: dict[str, set[str]] = {}
    for output in manifest["outputs"]:
        spec = spec_for(output["type"])
        ids = seen.setdefault(output["type"], set())
        first_line = 1
        for batch in batched(iter_lines(s3, output), BATCH_LINES):
            exported[output["type"]] += len(batch)
            frame, rejected = flatten_file(spec, batch, source, run, output["key"], ids, first_line)
            copy_frame(conn, spec, frame)
            copy_rejected(conn, source, run, rejected)
            quarantined.update(item.rule for item in rejected)
            first_line += len(batch)
    del seen

    for table in tables:
        conn.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(*table.split("."))))
    quarantined.update(apply_rules(conn, source))
    accounting = record_accounting(conn, source, run, exported)
    conn.execute("RESET ROLE")

    unmatched = [row for row in accounting if not row.matched]
    if unmatched:
        raise RuntimeError(f"DQ-03: resource accounting does not balance: {unmatched}")
    return LoadSummary(
        rows_by_type={row.resource_type: row.raw_rows for row in accounting},
        quarantined_by_rule=dict(sorted(quarantined.items())),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", default="hospital_a", choices=sorted(SOURCES))
    parser.add_argument(
        "--run", default=None, help="run id or release; omit for the latest full run"
    )
    args = parser.parse_args(argv)
    started = time.monotonic()
    source = SOURCES[args.source]
    s3 = landing_client()
    if source.kind == "release":
        run = args.run or DEFAULT_RELEASE
        manifest = release_manifest(s3, run)
    else:
        run = args.run or latest_run(s3, source.name)
        manifest = read_manifest(s3, source.name, run)
    with psycopg.connect(warehouse_dsn()) as conn:
        loaded = load_manifest(conn, s3, source.name, run, manifest, source.expected_types)
    summary = {
        "source": args.source,
        "run": run,
        "rows": sum(loaded.rows_by_type.values()),
        "rows_by_type": loaded.rows_by_type,
        "quarantined": sum(loaded.quarantined_by_rule.values()),
        "quarantined_by_rule": loaded.quarantined_by_rule,
        "seconds": round(time.monotonic() - started, 1),
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
