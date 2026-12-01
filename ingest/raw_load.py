"""Load a landed Bulk Data run into the raw_phi.fhir_* tables (FR-ING3, FR-ING4).

A run is read from its manifest (``<source>/bulk/<run id>/manifest.json``, see
ingest.bulk_export) and only once its ``_SUCCESS`` marker exists. The export must list every
expected resource type (DQ-01). Every landed file is checked against the SHA-256 and line count
the export recorded, flattened into a typed Polars frame (ingest.flatten) and copied into its
resource type's table; a line that cannot be flattened, or repeats an id, is quarantined
instead. Post-load rules then quarantine orphans and impossible dates, and resource accounting
must balance (ingest.accounting, DQ-03 to DQ-05).

A full run replaces the source's raw and quarantined rows in one transaction, as the engineer
role that owns the tables, so readers see the previous run or the new one and never a mix.
Incremental runs (``_since``) are refused here: their upsert is FR-ING5.

Usage (normally through `make fhir-flatten`):
    uv run python -m ingest.raw_load --source hospital_a [--run 20261201T074301Z]
"""

import argparse
import gzip
import hashlib
import json
import sys
import time
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import polars as pl
import psycopg
from psycopg import sql
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn
from ingest.accounting import Rejected, apply_rules, copy_rejected, record_accounting
from ingest.flatten import (
    SPECS,
    RejectedResourceError,
    TableSpec,
    flatten_line,
    to_copy_csv,
    to_frame,
)
from ingest.landing import BUCKET, landing_client

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

Conn = psycopg.Connection[TupleRow]


@dataclass(frozen=True, slots=True)
class LoadSummary:
    rows_by_type: dict[str, int]
    quarantined_by_rule: dict[str, int]


def run_prefix(source: str, run: str) -> str:
    return f"{source}/bulk/{run}/"


def _keys(s3: "S3Client", prefix: str, delimiter: str | None = None) -> list[str]:
    """Object keys (or, with a delimiter, common prefixes) under ``prefix``, every page."""
    found: list[str] = []
    token: str | None = None
    while True:
        args: dict[str, Any] = {"Bucket": BUCKET, "Prefix": prefix}
        if delimiter:
            args["Delimiter"] = delimiter
        if token:
            args["ContinuationToken"] = token
        page = s3.list_objects_v2(**args)
        if delimiter:
            found += [item["Prefix"] for item in page.get("CommonPrefixes", [])]
        else:
            found += [item["Key"] for item in page.get("Contents", [])]
        if not page.get("IsTruncated"):
            return found
        token = page["NextContinuationToken"]


def is_complete(s3: "S3Client", source: str, run: str) -> bool:
    marker = run_prefix(source, run) + "_SUCCESS"
    return marker in _keys(s3, marker)


def _manifest(s3: "S3Client", source: str, run: str) -> dict[str, Any]:
    body = s3.get_object(Bucket=BUCKET, Key=run_prefix(source, run) + "manifest.json")["Body"]
    manifest: dict[str, Any] = json.loads(body.read())
    return manifest


def latest_run(s3: "S3Client", source: str) -> str:
    """The newest full run of ``source`` whose export finished (has ``_SUCCESS``). Incremental
    runs are skipped: they are loaded by FR-ING5 on top of a full run."""
    runs = sorted(
        (prefix.rstrip("/").rsplit("/", 1)[-1] for prefix in _keys(s3, f"{source}/bulk/", "/")),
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
    unknown = sorted({output["type"] for output in manifest["outputs"]} - SPECS.keys())
    if unknown:
        raise ValueError(f"no flattener for resource types: {', '.join(unknown)}")
    return manifest


def read_lines(s3: "S3Client", output: dict[str, Any]) -> list[str]:
    """A landed file's NDJSON lines, checked against the export's SHA-256 and line count."""
    data = s3.get_object(Bucket=BUCKET, Key=output["key"])["Body"].read()
    if hashlib.sha256(data).hexdigest() != output["sha256"]:
        raise ValueError(f"{output['key']}: SHA-256 differs from the export manifest")
    lines = gzip.decompress(data).decode("utf-8").split("\n")
    if lines[-1] == "":
        lines.pop()
    if len(lines) != output["lines"]:
        raise ValueError(f"{output['key']}: {len(lines)} lines, manifest says {output['lines']}")
    return lines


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
) -> tuple[pl.DataFrame, list[Rejected]]:
    """One landed file as a typed frame plus its rejected lines. ``seen`` holds the ids of
    this type already loaded in the run: a repeated id is rejected, the first one kept."""
    rows = []
    rejected = []
    for number, line in enumerate(lines, start=1):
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
    """Replace ``source``'s raw and quarantined rows with the run, inside the caller's
    transaction, and record its resource accounting."""
    manifest = read_manifest(s3, source, run)
    exported = Counter[str]()
    for output in manifest["outputs"]:
        exported[output["type"]] += output["lines"]
    missing = sorted(set(expected_types) - {output["type"] for output in manifest["outputs"]})
    if missing:
        raise RuntimeError(f"DQ-01: the export lists no {', '.join(missing)}")

    conn.execute("SET LOCAL ROLE engineer")
    conn.execute("SET LOCAL TIME ZONE 'UTC'")
    for spec in SPECS.values():
        conn.execute(sql.SQL("DELETE FROM {} WHERE source = %s").format(_table(spec)), (source,))
    conn.execute("DELETE FROM raw_phi.fhir_quarantine WHERE source = %s", (source,))

    quarantined = Counter[str]()
    seen: dict[str, set[str]] = {resource_type: set() for resource_type in SPECS}
    for output in manifest["outputs"]:
        spec = SPECS[output["type"]]
        frame, rejected = flatten_file(
            spec, read_lines(s3, output), source, run, output["key"], seen[spec.resource_type]
        )
        copy_frame(conn, spec, frame)
        copy_rejected(conn, source, run, rejected)
        quarantined.update(item.rule for item in rejected)
    del seen

    for spec in SPECS.values():
        conn.execute(sql.SQL("ANALYZE {}").format(_table(spec)))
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
    parser.add_argument("--source", default="hospital_a", help="landing prefix of the source")
    parser.add_argument("--run", default=None, help="run id; omit for the latest complete run")
    args = parser.parse_args(argv)
    started = time.monotonic()
    s3 = landing_client()
    run = args.run or latest_run(s3, args.source)
    with psycopg.connect(warehouse_dsn()) as conn:
        loaded = load_run(conn, s3, args.source, run)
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
