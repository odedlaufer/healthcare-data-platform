"""Scrub the clinical notes into the de-identified zone (FR-DE4).

Runs after deid.build, which empties deid.document_reference. In one transaction as the
engineer role, every raw DocumentReference whose patient has a golden person is copied with
its record keys, the person's key and its date shifted like every other record (deid.build),
and its note text scrubbed (deid.scrub) in parallel worker processes, one Presidio engine
each. A note in which the deterministic detectors still find anything after scrubbing is
dropped: kept as a record, without its text. Accounting and DQ-09 are recorded in
ops.deid_accounting as for the other tables; unless they balance nothing is published.

``--limit N`` scrubs only the first N notes to measure the rate, and writes nothing.

Usage (normally through `make deid-notes`):
    uv run python -m deid.notes [--workers N] [--limit N] [--model en_core_web_md]
"""

import argparse
import json
import os
import sys
import time
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from multiprocessing import Pool
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from deid.build import (
    Conn,
    TableSpec,
    account,
    balanced,
    create_patient_person,
    load_record_keys,
    record_accounting,
)
from deid.keys import Keys, load_key
from deid.patterns import PatientIdentifiers
from deid.scrub import (
    DEFAULT_MODEL,
    SCORE_THRESHOLD,
    ScrubResult,
    entity_totals,
    init_worker,
    scrub_in_worker,
)
from hdp_env import warehouse_dsn

NOTE_SPEC = TableSpec(
    "document_reference",
    "DocumentReference",
    ("status", "type_system", "type_code", "type_display", "content_type"),
    ("document_at",),
)
READ_BATCH = 2_000
ScrubMap = Callable[[Sequence[tuple[str | None, PatientIdentifiers]]], list[ScrubResult]]

NOTES_QUERY = (
    "SELECT rk.key, pp.person_key, ek.key, r.source, r.status, r.type_system, r.type_code,"
    " r.type_display, r.content_type, r.document_at + make_interval(days => pp.shift),"
    " r.note_text, p.given_names, p.family_name, p.mrn, p.phone, p.address_line, p.city"
    " FROM raw_phi.fhir_document_reference r"
    " JOIN pg_temp.patient_person pp ON pp.source = r.source AND pp.patient_id = r.patient_id"
    " JOIN pg_temp.record_key rk ON rk.source = r.source AND rk.kind = 'DocumentReference'"
    " AND rk.id = r.resource_id"
    " LEFT JOIN pg_temp.record_key ek ON ek.source = r.source AND ek.kind = 'Encounter'"
    " AND ek.id = r.encounter_id"
    " LEFT JOIN raw_phi.fhir_patient p ON p.source = r.source AND p.resource_id = r.patient_id"
    " ORDER BY rk.key LIMIT %s"
)
COPY_NOTES = (
    "COPY deid.document_reference (document_reference_key, person_key, encounter_key, source,"
    " status, type_system, type_code, type_display, content_type, document_at, note_text,"
    " scrub_status, scrub_entities) FROM STDIN"
)


def build_notes(
    conn: Conn, keys: Keys, scrub_map: ScrubMap, limit: int | None = None
) -> dict[str, Any]:
    """Scrub and write the notes inside the caller's transaction. Returns the counts."""
    conn.execute("SET LOCAL ROLE engineer")
    conn.execute("SET LOCAL TimeZone = 'UTC'")
    conn.execute("TRUNCATE deid.document_reference")
    create_patient_person(conn)
    load_record_keys(conn, keys, [NOTE_SPEC])
    statuses: Counter[str] = Counter()
    entities: Counter[str] = Counter()
    with conn.cursor(name="notes") as notes:
        notes.execute(NOTES_QUERY, (limit,))
        while rows := notes.fetchmany(READ_BATCH):
            items = [(row[10], PatientIdentifiers(*row[11:17])) for row in rows]
            results = scrub_map(items)
            with conn.cursor() as cur, cur.copy(COPY_NOTES) as copy:
                for row, result in zip(rows, results, strict=True):
                    copy.write_row((*row[:10], result.text, result.status, Jsonb(result.entities)))
            statuses.update(result.status for result in results)
            entities.update(entity_totals(results))
    table = account(conn, NOTE_SPEC)
    conn.execute("RESET ROLE")
    return {
        "notes": dict(sorted(statuses.items())),
        "entities": dict(sorted(entities.items())),
        "table": table,
        "balanced": balanced(table),
    }


def default_workers() -> int:
    return max(1, (os.cpu_count() or 2) - 2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workers", type=int, default=default_workers())
    parser.add_argument("--limit", type=int, help="scrub the first N notes and write nothing")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="spaCy model for Presidio")
    args = parser.parse_args(argv)
    started = time.monotonic()
    run = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    keys = Keys(load_key())
    with (
        Pool(args.workers, initializer=init_worker, initargs=(args.model, SCORE_THRESHOLD)) as pool,
        psycopg.connect(warehouse_dsn()) as conn,
    ):

        def scrub_map(items: Sequence[tuple[str | None, PatientIdentifiers]]) -> list[ScrubResult]:
            return pool.map(scrub_in_worker, items, chunksize=8)

        result = build_notes(conn, keys, scrub_map, args.limit)
        publish = args.limit is None and result["balanced"]
        if publish:
            conn.commit()
        else:
            conn.rollback()  # a measurement, or a failed build: nothing is published
        if args.limit is None:
            record_accounting(conn, run, {NOTE_SPEC.name: result["table"]})
    seconds = time.monotonic() - started
    scrubbed = sum(result["notes"].values())
    summary = {
        "run": run,
        "workers": args.workers,
        "model": args.model,
        **result,
        "published": publish,
        "seconds": round(seconds, 1),
        "notes_per_second": round(scrubbed / seconds, 1) if seconds else None,
    }
    print(json.dumps(summary, indent=2))
    if args.limit is None and not publish:
        print("accounting or DQ-09 failed: nothing was published", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
