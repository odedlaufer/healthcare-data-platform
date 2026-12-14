"""PHI leak scan over the de-identified and published zones (FR-DE5, DQ-08).

Every text column of every table in deid, cdm and marts is scanned (deid.person_map, the
steward-only re-identification map, is the one exception), each distinct value once:

- the deterministic detectors (deid.patterns): phones, SSNs, e-mail, record numbers, dates,
  street addresses, ages over 89;
- every patient's distinctive identifiers from the identified zone: name tokens that carry
  Synthea's digits (Maria218), full names without them (maria bahringer), and record numbers.

Findings are recorded in ops.phi_scan_finding as counts per column and detector, never the
values. Then the planted PHI is scored: each value in truth.injected_phi is looked for in its
note in deid.document_reference (the note's record key is computed with the HMAC key). This
is measurement only; the scan itself never reads the truth.

DQ-08 passes when there is no finding and no planted value is found; ``--gate`` exits 1
otherwise. The PRD's Phase 3 gate is that the scan finds 0 of the planted PHI.

The mpi_deid_omop DAG scans deid before it builds the CDM, so a note the scrubber missed stops
the run before anything is published from it (CH-2), and scans everything again after.

Usage (normally through `make deid-scan`):
    uv run python -m deid.scan [--gate] [--schemas deid cdm marts]
"""

import argparse
import json
import re
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import pairwise
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from deid.keys import Keys, load_key
from deid.patterns import pattern_spans
from hdp_env import warehouse_dsn

Conn = psycopg.Connection[TupleRow]

SCANNED_SCHEMAS = ("deid", "cdm", "marts")
EXCLUDED_TABLES = frozenset({("deid", "person_map")})
TEXT_TYPES = ("text", "character varying", "character")
BATCH = 5_000
MIN_TOKEN = 4

_TOKEN = re.compile(r"[A-Za-z0-9]+(?:['-][A-Za-z0-9]+)*")
_TRAILING_DIGITS = re.compile(r"\d+$")


def tokens(text: str) -> list[str]:
    return [token.lower() for token in _TOKEN.findall(text)]


# Identifiers -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Identifiers:
    """Every patient's distinctive identifiers, as lower-case tokens and token pairs."""

    name_tokens: frozenset[str] = frozenset()
    full_names: frozenset[tuple[str, str]] = frozenset()
    record_numbers: frozenset[str] = frozenset()


def identifiers(
    people: Iterable[tuple[str | None, str | None]], record_numbers: Iterable[str | None]
) -> Identifiers:
    """From (given names, family name) pairs and record numbers. Name tokens count only when
    they carry digits as well as letters, so common words are never matched alone; names
    without digits count as a given and family name side by side."""
    name_tokens: set[str] = set()
    full_names: set[tuple[str, str]] = set()
    for given, family in people:
        given_tokens, family_tokens = tokens(given or ""), tokens(family or "")
        for token in given_tokens + family_tokens:
            if len(token) >= MIN_TOKEN and re.search(r"\d", token) and re.search(r"[a-z]", token):
                name_tokens.add(token)
        if given_tokens and family_tokens:
            first = _TRAILING_DIGITS.sub("", given_tokens[0])
            last = _TRAILING_DIGITS.sub("", family_tokens[-1])
            if len(first) >= 2 and len(last) >= 2:
                full_names.add((first, last))
    numbers = {token for n in record_numbers if n for token in [n.lower()] if len(token) >= 6}
    return Identifiers(frozenset(name_tokens), frozenset(full_names), frozenset(numbers))


def scan_value(text: str, ids: Identifiers) -> set[str]:
    """The detectors that find anything in the value."""
    found = {span.entity for span in pattern_spans(text)}
    words = tokens(text)
    if ids.name_tokens.intersection(words):
        found.add("KNOWN_NAME")
    if ids.full_names and any(pair in ids.full_names for pair in pairwise(words)):
        found.add("KNOWN_FULL_NAME")
    if ids.record_numbers.intersection(words):
        found.add("KNOWN_MRN")
    return found


# Planted PHI -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Planted:
    document_id: str
    kind: str
    value: str


@dataclass(frozen=True, slots=True)
class PlantedScore:
    values: int = 0
    found: int = 0
    in_dropped_notes: int = 0
    missing_notes: int = 0
    by_kind: dict[str, dict[str, int]] = field(default_factory=dict)


def score_planted(
    planted: Iterable[Planted], notes: Mapping[str, tuple[str | None, str]]
) -> PlantedScore:
    """Each planted value against its note (document id: (scrubbed text, scrub status)). A
    value counts as found when it is in the text, ignoring case."""
    by_kind: dict[str, dict[str, int]] = defaultdict(lambda: {"values": 0, "found": 0})
    values = found = dropped = missing = 0
    for item in planted:
        values += 1
        by_kind[item.kind]["values"] += 1
        note = notes.get(item.document_id)
        if note is None:
            missing += 1
            continue
        text, status = note
        if status == "dropped":
            dropped += 1
        if text is not None and item.value.lower() in text.lower():
            found += 1
            by_kind[item.kind]["found"] += 1
    return PlantedScore(values, found, dropped, missing, dict(sorted(by_kind.items())))


# The warehouse -----------------------------------------------------------------------------


def text_columns(
    conn: Conn, schemas: tuple[str, ...] = SCANNED_SCHEMAS
) -> list[tuple[str, str, str]]:
    rows = conn.execute(
        "SELECT c.table_schema, c.table_name, c.column_name FROM information_schema.columns c"
        " JOIN information_schema.tables t USING (table_schema, table_name)"
        " WHERE c.table_schema = ANY(%s) AND c.data_type = ANY(%s) AND t.table_type = 'BASE TABLE'"
        " ORDER BY 1, 2, c.ordinal_position",
        (list(schemas), list(TEXT_TYPES)),
    ).fetchall()
    return [(s, t, c) for s, t, c in rows if (s, t) not in EXCLUDED_TABLES]


def read_identifiers(conn: Conn) -> Identifiers:
    people = conn.execute(
        "SELECT given_names, family_name FROM raw_phi.fhir_patient"
        " UNION SELECT first_name, last_name FROM raw_phi.clinic_b_patient"
    ).fetchall()
    numbers = conn.execute(
        "SELECT mrn FROM raw_phi.fhir_patient UNION SELECT mrn FROM raw_phi.clinic_b_patient"
    ).fetchall()
    return identifiers([(row[0], row[1]) for row in people], [row[0] for row in numbers])


def scan_column(
    conn: Conn, schema: str, table: str, column: str, ids: Identifiers
) -> tuple[int, Counter[str]]:
    """Distinct values scanned, and the values each detector finds something in."""
    query = sql.SQL("SELECT DISTINCT {c} FROM {s}.{t} WHERE {c} IS NOT NULL").format(
        c=sql.Identifier(column), s=sql.Identifier(schema), t=sql.Identifier(table)
    )
    scanned = 0
    found: Counter[str] = Counter()
    with conn.cursor(name="scan_values") as cur:
        cur.execute(query)
        while rows := cur.fetchmany(BATCH):
            for (value,) in rows:
                scanned += 1
                found.update(scan_value(str(value), ids))
    return scanned, found


def read_planted(conn: Conn, keys: Keys) -> PlantedScore:
    planted = [
        Planted(row[0], row[1], row[2])
        for row in conn.execute("SELECT document_id, kind, value FROM truth.injected_phi")
    ]
    key_of = {
        document_id: keys.record_key("hospital_a", "DocumentReference", document_id)
        for document_id in {p.document_id for p in planted}
    }
    by_key = {key: document_id for document_id, key in key_of.items()}
    rows = conn.execute(
        "SELECT document_reference_key, note_text, scrub_status FROM deid.document_reference"
        " WHERE document_reference_key = ANY(%s)",
        (list(by_key),),
    ).fetchall()
    notes = {by_key[row[0]]: (row[1], row[2]) for row in rows}
    return score_planted(planted, notes)


def scan(
    conn: Conn, keys: Keys, run: str, schemas: tuple[str, ...] = SCANNED_SCHEMAS
) -> dict[str, Any]:
    """Scan, score and record inside the caller's transaction. Returns the results."""
    conn.execute("SET LOCAL ROLE engineer")
    ids = read_identifiers(conn)
    columns = text_columns(conn, schemas)
    findings: list[tuple[str, str, str, str, int]] = []
    values = 0
    for schema, table, column in columns:
        scanned, found = scan_column(conn, schema, table, column, ids)
        values += scanned
        findings += [(schema, table, column, d, n) for d, n in sorted(found.items())]
    planted = read_planted(conn, keys)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO ops.phi_scan (run_id, columns_scanned, values_scanned, findings,"
            " planted_values, planted_found, planted_in_dropped_notes, planted_missing_notes,"
            " planted_by_kind) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                run,
                len(columns),
                values,
                sum(f[4] for f in findings),
                planted.values,
                planted.found,
                planted.in_dropped_notes,
                planted.missing_notes,
                Jsonb(planted.by_kind),
            ),
        )
        cur.executemany(
            "INSERT INTO ops.phi_scan_finding (run_id, table_schema, table_name, column_name,"
            " detector, values_found) VALUES (%s, %s, %s, %s, %s, %s)",
            [(run, *finding) for finding in findings],
        )
        passed = cur.execute(
            "SELECT dq08_passed FROM ops.phi_scan WHERE run_id = %s", (run,)
        ).fetchone()
    conn.execute("RESET ROLE")
    return {
        "columns_scanned": len(columns),
        "values_scanned": values,
        "findings": [
            {"column": f"{s}.{t}.{c}", "detector": d, "values": n} for s, t, c, d, n in findings
        ],
        "planted": {
            "values": planted.values,
            "found": planted.found,
            "in_dropped_notes": planted.in_dropped_notes,
            "missing_notes": planted.missing_notes,
            "by_kind": planted.by_kind,
        },
        "dq08_passed": bool(passed and passed[0]),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--gate", action="store_true", help="exit 1 when DQ-08 fails")
    parser.add_argument(
        "--schemas",
        nargs="+",
        choices=SCANNED_SCHEMAS,
        default=list(SCANNED_SCHEMAS),
        help="scan only these (the DAG scans deid before the CDM is built, CH-2)",
    )
    args = parser.parse_args(argv)
    started = time.monotonic()
    run = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    keys = Keys(load_key())
    with psycopg.connect(warehouse_dsn()) as conn:
        result = scan(conn, keys, run, tuple(args.schemas))
    print(
        json.dumps(
            {"run": run, **result, "seconds": round(time.monotonic() - started, 1)}, indent=2
        )
    )
    if args.gate and not result["dq08_passed"]:
        print("DQ-08 failed: PHI found in the de-identified zone", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
