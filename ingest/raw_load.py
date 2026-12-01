"""Load a landed Bulk Data run into the raw_phi.fhir_* tables (FR-ING3).

A run is read from its manifest (``<source>/bulk/<run id>/manifest.json``, see
ingest.bulk_export) and only once its ``_SUCCESS`` marker exists. Every landed file is checked
against the SHA-256 and line count the export recorded, flattened into a typed Polars frame
(ingest.flatten) and copied into its resource type's table.

A full run replaces the source's rows in one transaction, as the engineer role that owns the
tables, so readers see the previous run or the new one and never a mix. Until resource
accounting with quarantine (FR-ING4) exists, a resource that cannot be flattened fails the
run, and so does any difference between exported lines and loaded rows. Incremental runs
(``_since``) are refused here: their upsert is FR-ING5.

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
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import polars as pl
import psycopg
from psycopg import sql
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn
from ingest.flatten import SPECS, TableSpec, flatten_lines, to_copy_csv
from ingest.landing import BUCKET, landing_client

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

Conn = psycopg.Connection[TupleRow]


@dataclass(frozen=True, slots=True)
class FlattenedFile:
    key: str
    spec: TableSpec
    frame: pl.DataFrame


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


def flatten_run(
    s3: "S3Client", source: str, run: str, manifest: dict[str, Any]
) -> Iterator[FlattenedFile]:
    """Every landed file of the run as a typed frame, one file at a time."""
    for output in manifest["outputs"]:
        spec = SPECS[output["type"]]
        frame = flatten_lines(spec, read_lines(s3, output), source, run)
        yield FlattenedFile(output["key"], spec, frame)


def _table(spec: TableSpec) -> sql.Identifier:
    return sql.Identifier(*spec.table.split("."))


def copy_frame(conn: Conn, spec: TableSpec, frame: pl.DataFrame) -> None:
    copy_sql = sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT csv)").format(
        _table(spec), sql.SQL(", ").join(map(sql.Identifier, frame.columns))
    )
    with conn.cursor() as cur, cur.copy(copy_sql) as copy:
        copy.write(to_copy_csv(frame))


def load_run(conn: Conn, s3: "S3Client", source: str, run: str) -> dict[str, int]:
    """Replace ``source``'s rows in every raw_phi.fhir_* table with the run, inside the
    caller's transaction. Returns rows loaded per resource type."""
    manifest = read_manifest(s3, source, run)
    expected = Counter[str]()
    for output in manifest["outputs"]:
        expected[output["type"]] += output["lines"]

    conn.execute("SET LOCAL ROLE engineer")
    conn.execute("SET LOCAL TIME ZONE 'UTC'")
    for spec in SPECS.values():
        conn.execute(sql.SQL("DELETE FROM {} WHERE source = %s").format(_table(spec)), (source,))
    for flattened in flatten_run(s3, source, run, manifest):
        copy_frame(conn, flattened.spec, flattened.frame)

    loaded = Counter[str]()
    for spec in SPECS.values():
        row = conn.execute(
            sql.SQL("SELECT count(*) FROM {} WHERE source = %s AND run_id = %s").format(
                _table(spec)
            ),
            (source, run),
        ).fetchone()
        if row and row[0]:
            loaded[spec.resource_type] = int(row[0])
    conn.execute("RESET ROLE")
    if loaded != expected:
        raise RuntimeError(
            f"resource accounting failed: exported {dict(expected)}, loaded {dict(loaded)}"
        )
    return dict(sorted(loaded.items()))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", default="hospital_a", help="landing prefix of the source")
    parser.add_argument("--run", default=None, help="run id; omit for the latest complete run")
    args = parser.parse_args(argv)
    started = time.monotonic()
    s3 = landing_client()
    run = args.run or latest_run(s3, args.source)
    with psycopg.connect(warehouse_dsn()) as conn:
        rows = load_run(conn, s3, args.source, run)
    summary = {
        "source": args.source,
        "run": run,
        "rows": sum(rows.values()),
        "rows_by_type": rows,
        "seconds": round(time.monotonic() - started, 1),
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
