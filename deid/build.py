"""Build the de-identified zone from raw_phi and the patient index (FR-DE1 to FR-DE3, DQ-09).

Every golden person (mpi.golden_person) gets a pseudonym and a date shift (deid.keys), kept in
the steward-only deid.person_map. Then, in one transaction as the engineer role:

- deid.person: one row per golden person, demographics from its anchor record (Hospital A,
  Clinic B or MIMIC), generalised (deid.generalise): gender, shifted birth date (withheld over
  89), shifted death, state, 3-digit ZIP, race and ethnicity. Names, address lines, cities,
  phones and record numbers are not carried.
- deid.encounter, condition, observation, medication_request, procedure, immunization: the
  typed columns of the raw tables, keyed by record keys instead of source ids, with the
  person's key and every date moved by the person's shift. The raw resource (jsonb) is not
  carried: it holds the identifiers this zone removes. A record whose patient has no golden
  person is left out and counted.

Record keys are computed in Python and loaded into a temporary table for the joins, so the
HMAC key never reaches the database. Dates are shifted in UTC, so a shift is exactly that many
24-hour days and every interval between a person's events is unchanged. DQ-09 checks it
independently: each de-identified date is joined back to its raw date and must differ by
exactly the shift. ops.deid_accounting records raw = de-identified + no person, and the shift
errors; unless every table balances with no error, the build is rolled back (nothing is
published), its accounting is still recorded and the command exits 1.

Clinical notes (DocumentReference) are scrubbed into deid.document_reference by deid.notes
after this build, which empties that table. MIMIC's other resource types come when the CDM
models need them (Phase 4).

Usage (normally through `make deid-build`):
    uv run python -m deid.build [--as-of YYYY-MM-DD]
"""

import argparse
import json
import sys
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import TupleRow

from deid.generalise import aged_90_plus, gender, zip3
from deid.keys import Keys, load_key
from hdp_env import warehouse_dsn
from mpi.standardise import state

Conn = psycopg.Connection[TupleRow]

BATCH = 50_000
FHIR_SOURCES = ("hospital_a", "mimic")


@dataclass(frozen=True, slots=True)
class Ref:
    column: str  # raw column holding the referenced id
    kind: str  # FHIR type of the reference, part of its record key
    key_column: str  # de-identified column holding its record key


@dataclass(frozen=True, slots=True)
class TableSpec:
    name: str
    kind: str
    columns: tuple[str, ...]
    dates: tuple[str, ...]
    refs: tuple[Ref, ...] = (Ref("encounter_id", "Encounter", "encounter_key"),)

    @property
    def raw(self) -> sql.Composed:
        return sql.SQL("raw_phi.{}").format(sql.Identifier(f"fhir_{self.name}"))

    @property
    def deid(self) -> sql.Composed:
        return sql.SQL("deid.{}").format(sql.Identifier(self.name))

    @property
    def key_column(self) -> str:
        return f"{self.name}_key"


SPECS = (
    TableSpec(
        "encounter",
        "Encounter",
        (
            "status",
            "class_code",
            "type_system",
            "type_code",
            "type_display",
            "reason_system",
            "reason_code",
            "reason_display",
            "identifier_system",
        ),
        ("start_at", "end_at"),
        (
            Ref("location_id", "Location", "location_key"),
            Ref("organization_id", "Organization", "organization_key"),
            Ref("practitioner_id", "Practitioner", "practitioner_key"),
            Ref("part_of_id", "Encounter", "part_of_key"),
        ),
    ),
    TableSpec(
        "condition",
        "Condition",
        (
            "clinical_status",
            "verification_status",
            "category_code",
            "code_system",
            "code",
            "code_display",
        ),
        ("onset_at", "abatement_at", "recorded_at"),
    ),
    TableSpec(
        "observation",
        "Observation",
        (
            "status",
            "category_code",
            "code_system",
            "code",
            "code_display",
            "value_number",
            "value_unit",
            "value_unit_code",
            "value_code_system",
            "value_code",
            "value_code_display",
            "value_text",
        ),
        ("effective_at",),
    ),
    TableSpec(
        "medication_request",
        "MedicationRequest",
        ("status", "intent", "medication_system", "medication_code", "medication_display"),
        ("authored_at",),
        (
            Ref("encounter_id", "Encounter", "encounter_key"),
            Ref("medication_id", "Medication", "medication_key"),
            Ref("requester_id", "Practitioner", "requester_key"),
        ),
    ),
    TableSpec(
        "procedure",
        "Procedure",
        ("status", "code_system", "code", "code_display"),
        ("performed_start", "performed_end"),
    ),
    TableSpec(
        "immunization",
        "Immunization",
        ("status", "vaccine_system", "vaccine_code", "vaccine_display"),
        ("occurrence_at",),
    ),
)


# Persons -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Anchor:
    """The demographics of a golden person's anchor record, as the source holds them."""

    gender: str | None
    birth_date: date | None
    deceased: bool
    deceased_at: datetime | None
    state: str | None
    postcode: str | None
    race_code: str | None = None
    ethnicity_code: str | None = None


@dataclass(frozen=True, slots=True)
class PersonRow:
    person_key: str
    sources: list[str]
    gender: str
    birth_date: date | None
    aged_90_plus: bool
    deceased: bool
    deceased_at: datetime | None
    state: str | None
    zip3: str | None
    race_code: str | None
    ethnicity_code: str | None


def person_row(
    person_key: str, shift: int, sources: list[str], anchor: Anchor, today: date
) -> PersonRow:
    """A person's de-identified demographics: shifted, generalised, no direct identifiers."""
    days = timedelta(days=shift)
    died = anchor.deceased_at.astimezone(UTC).date() if anchor.deceased_at else None
    oldest = aged_90_plus(anchor.birth_date, died, today)
    return PersonRow(
        person_key=person_key,
        sources=sorted(sources),
        gender=gender(anchor.gender),
        birth_date=None if oldest or anchor.birth_date is None else anchor.birth_date + days,
        aged_90_plus=oldest,
        deceased=anchor.deceased or anchor.deceased_at is not None,
        deceased_at=anchor.deceased_at + days if anchor.deceased_at else None,
        state=state(anchor.state),
        zip3=zip3(anchor.postcode),
        race_code=anchor.race_code,
        ethnicity_code=anchor.ethnicity_code,
    )


def read_anchors(conn: Conn) -> dict[str, Anchor]:
    """Every source record a golden person can be anchored on, by golden id."""
    anchors: dict[str, Anchor] = {}
    for row in conn.execute(
        "SELECT source, resource_id, gender, birth_date, deceased, deceased_at, state,"
        " postal_code, race_code, ethnicity_code FROM raw_phi.fhir_patient"
    ):
        anchors[f"{row[0]}/{row[1]}"] = Anchor(*row[2:])
    for row in conn.execute("SELECT mrn, sex, dob, state, zip FROM raw_phi.clinic_b_patient"):
        anchors[f"clinic_b/{row[0]}"] = Anchor(row[1], row[2], False, None, row[3], row[4])
    return anchors


def build_persons(conn: Conn, keys: Keys, today: date) -> tuple[int, int]:
    """Write deid.person_map and deid.person. Returns persons and those aged 90 or more."""
    sources = {
        row[0]: list(row[1])
        for row in conn.execute(
            "SELECT golden_id, array_agg(DISTINCT source) FROM mpi.person_links GROUP BY golden_id"
        )
    }
    anchors = read_anchors(conn)
    golden_ids = [
        row[0] for row in conn.execute("SELECT golden_id FROM mpi.golden_person ORDER BY 1")
    ]
    missing = [golden_id for golden_id in golden_ids if golden_id not in anchors]
    if missing:
        raise RuntimeError(
            f"{len(missing)} golden persons have no anchor record, e.g. {missing[0]}"
        )
    persons: list[PersonRow] = []
    with conn.cursor() as cur:
        with cur.copy(
            "COPY deid.person_map (golden_id, person_key, date_shift_days) FROM STDIN"
        ) as copy:
            for golden_id in golden_ids:
                person_key, shift = keys.person_key(golden_id), keys.date_shift(golden_id)
                copy.write_row((golden_id, person_key, shift))
                persons.append(
                    person_row(
                        person_key, shift, sources.get(golden_id, []), anchors[golden_id], today
                    )
                )
        with cur.copy(
            "COPY deid.person (person_key, sources, gender, birth_date, aged_90_plus, deceased,"
            " deceased_at, state, zip3, race_code, ethnicity_code) FROM STDIN"
        ) as copy:
            for p in persons:
                copy.write_row(
                    (
                        p.person_key,
                        p.sources,
                        p.gender,
                        p.birth_date,
                        p.aged_90_plus,
                        p.deceased,
                        p.deceased_at,
                        p.state,
                        p.zip3,
                        p.race_code,
                        p.ethnicity_code,
                    )
                )
    return len(persons), sum(p.aged_90_plus for p in persons)


# Clinical records --------------------------------------------------------------------------


def id_query(specs: Iterable[TableSpec]) -> sql.Composed:
    """Every distinct (source, kind, id) a record key is needed for."""
    parts = []
    for spec in specs:
        parts.append(
            sql.SQL("SELECT source, {kind} AS kind, resource_id AS id FROM {raw}").format(
                kind=sql.Literal(spec.kind), raw=spec.raw
            )
        )
        for ref in spec.refs:
            parts.append(
                sql.SQL(
                    "SELECT source, {kind}, {column} FROM {raw} WHERE {column} IS NOT NULL"
                ).format(
                    kind=sql.Literal(ref.kind), column=sql.Identifier(ref.column), raw=spec.raw
                )
            )
    return sql.SQL("SELECT DISTINCT source, kind, id FROM ({}) ids").format(
        sql.SQL(" UNION ALL ").join(parts)
    )


def load_record_keys(conn: Conn, keys: Keys, specs: Iterable[TableSpec]) -> int:
    """Fill pg_temp.record_key, in batches so memory stays flat. Returns the keys loaded."""
    conn.execute(
        "CREATE TEMP TABLE record_key (source text, kind text, id text, key bigint NOT NULL,"
        " PRIMARY KEY (source, kind, id), UNIQUE (kind, key)) ON COMMIT DROP"
    )
    loaded = 0
    with conn.cursor(name="record_ids") as ids:
        ids.execute(id_query(specs))
        while rows := ids.fetchmany(BATCH):
            with conn.cursor() as cur, cur.copy("COPY pg_temp.record_key FROM STDIN") as copy:
                for source, kind, record_id in rows:
                    copy.write_row(
                        (source, kind, record_id, keys.record_key(source, kind, record_id))
                    )
            loaded += len(rows)
    conn.execute("ANALYZE pg_temp.record_key")
    return loaded


def insert_query(spec: TableSpec) -> sql.Composed:
    targets = [spec.key_column, "person_key", *(r.key_column for r in spec.refs), "source"]
    targets += [*spec.columns, *spec.dates]
    values: list[sql.Composable] = [sql.SQL("rk.key"), sql.SQL("pp.person_key")]
    values += [sql.SQL("{}.key").format(sql.Identifier(f"ref{i}")) for i in range(len(spec.refs))]
    values += [sql.SQL("r.source")]
    values += [sql.SQL("r.{}").format(sql.Identifier(c)) for c in spec.columns]
    values += [
        sql.SQL("r.{} + make_interval(days => pp.shift)").format(sql.Identifier(c))
        for c in spec.dates
    ]
    joins = [
        sql.SQL(
            "LEFT JOIN pg_temp.record_key {alias} ON {alias}.source = r.source"
            " AND {alias}.kind = {kind} AND {alias}.id = r.{column}"
        ).format(
            alias=sql.Identifier(f"ref{i}"),
            kind=sql.Literal(ref.kind),
            column=sql.Identifier(ref.column),
        )
        for i, ref in enumerate(spec.refs)
    ]
    return sql.SQL(
        "INSERT INTO {deid} ({targets}) SELECT {values} FROM {raw} r"
        " JOIN pg_temp.patient_person pp ON pp.source = r.source AND pp.patient_id = r.patient_id"
        " JOIN pg_temp.record_key rk ON rk.source = r.source AND rk.kind = {kind}"
        " AND rk.id = r.resource_id {joins}"
    ).format(
        deid=spec.deid,
        targets=sql.SQL(", ").join(map(sql.Identifier, targets)),
        values=sql.SQL(", ").join(values),
        raw=spec.raw,
        kind=sql.Literal(spec.kind),
        joins=sql.SQL(" ").join(joins),
    )


def shift_errors_query(spec: TableSpec) -> sql.Composed:
    """DQ-09: de-identified dates that are not their raw date moved by exactly the shift."""
    wrong = [
        sql.SQL(
            "(d.{c} IS NULL) <> (r.{c} IS NULL)"
            " OR extract(epoch FROM d.{c} - r.{c}) <> pp.shift * 86400"
        ).format(c=sql.Identifier(c))
        for c in spec.dates
    ]
    return sql.SQL(
        "SELECT count(*) FROM {deid} d"
        " JOIN pg_temp.record_key rk ON rk.kind = {kind} AND rk.key = d.{key}"
        " JOIN {raw} r ON r.source = rk.source AND r.resource_id = rk.id"
        " JOIN pg_temp.patient_person pp ON pp.source = r.source AND pp.patient_id = r.patient_id"
        " WHERE pp.person_key <> d.person_key OR {wrong}"
    ).format(
        deid=spec.deid,
        kind=sql.Literal(spec.kind),
        key=sql.Identifier(spec.key_column),
        raw=spec.raw,
        wrong=sql.SQL(" OR ").join(wrong),
    )


def count(conn: Conn, query: sql.Composed) -> int:
    row = conn.execute(query).fetchone()
    if row is None:
        raise RuntimeError("count returned no row")
    value: int = row[0]
    return value


def build_table(conn: Conn, spec: TableSpec) -> dict[str, int]:
    conn.execute(insert_query(spec))
    return account(conn, spec)


def account(conn: Conn, spec: TableSpec) -> dict[str, int]:
    """Raw, de-identified and no-person rows of a built table, and its DQ-09 shift errors."""
    return {
        "raw_rows": count(conn, sql.SQL("SELECT count(*) FROM {}").format(spec.raw)),
        "deid_rows": count(conn, sql.SQL("SELECT count(*) FROM {}").format(spec.deid)),
        "no_person_rows": count(
            conn,
            sql.SQL(
                "SELECT count(*) FROM {} r WHERE NOT EXISTS (SELECT FROM pg_temp.patient_person pp"
                " WHERE pp.source = r.source AND pp.patient_id = r.patient_id)"
            ).format(spec.raw),
        ),
        "shift_errors": count(conn, shift_errors_query(spec)),
    }


def balanced(result: Mapping[str, int]) -> bool:
    return (
        result["raw_rows"] == result["deid_rows"] + result["no_person_rows"]
        and result["shift_errors"] == 0
    )


# The run -----------------------------------------------------------------------------------


# Every deid table; document_reference is filled by deid.notes after this build.
DEID_TABLES = ("person_map", "person", *(spec.name for spec in SPECS), "document_reference")


def record_accounting(conn: Conn, run: str, tables: Mapping[str, Mapping[str, int]]) -> None:
    """Record the build's accounting, in its own transaction, so a failed build is recorded too."""
    with conn.transaction():
        conn.execute("SET LOCAL ROLE engineer")
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO ops.deid_accounting (run_id, table_name, raw_rows, deid_rows,"
                " no_person_rows, shift_errors) VALUES (%s, %s, %s, %s, %s, %s)",
                [
                    (
                        run,
                        name,
                        t["raw_rows"],
                        t["deid_rows"],
                        t["no_person_rows"],
                        t["shift_errors"],
                    )
                    for name, t in tables.items()
                ],
            )


def create_patient_person(conn: Conn) -> None:
    """pg_temp.patient_person: each FHIR source patient's person key and date shift."""
    conn.execute(
        "CREATE TEMP TABLE patient_person ON COMMIT DROP AS"
        " SELECT l.source, l.source_id AS patient_id, m.person_key, m.date_shift_days AS shift"
        " FROM mpi.person_links l JOIN deid.person_map m USING (golden_id)"
        " WHERE l.source = ANY(%s)",
        (list(FHIR_SOURCES),),
    )
    conn.execute("ALTER TABLE pg_temp.patient_person ADD PRIMARY KEY (source, patient_id)")


def rebuild(conn: Conn, keys: Keys, today: date) -> dict[str, Any]:
    """Replace the de-identified zone inside the caller's transaction. Returns the counts."""
    conn.execute("SET LOCAL ROLE engineer")
    conn.execute("SET LOCAL TimeZone = 'UTC'")
    conn.execute(
        sql.SQL("TRUNCATE {}").format(
            sql.SQL(", ").join(sql.SQL("deid.{}").format(sql.Identifier(t)) for t in DEID_TABLES)
        )
    )
    persons, oldest = build_persons(conn, keys, today)
    create_patient_person(conn)
    record_keys = load_record_keys(conn, keys, SPECS)
    tables = {spec.name: build_table(conn, spec) for spec in SPECS}
    conn.execute("RESET ROLE")
    return {
        "persons": persons,
        "aged_90_plus": oldest,
        "record_keys": record_keys,
        "tables": tables,
        "balanced": all(balanced(t) for t in tables.values()),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--as-of",
        type=date.fromisoformat,
        default=datetime.now(UTC).date(),
        help="the date ages of the living are taken on (default: today)",
    )
    args = parser.parse_args(argv)
    started = time.monotonic()
    run = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    keys = Keys(load_key())
    with psycopg.connect(warehouse_dsn()) as conn:
        result = rebuild(conn, keys, args.as_of)
        if result["balanced"]:
            conn.commit()
        else:
            conn.rollback()  # nothing is published
        record_accounting(conn, run, result["tables"])
    print(
        json.dumps(
            {"run": run, **result, "seconds": round(time.monotonic() - started, 1)}, indent=2
        )
    )
    if not result["balanced"]:
        print("DQ-09 or accounting failed: nothing was published", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
