"""Quarantine and resource accounting for a raw load (FR-ING4, DQ-03 to DQ-05).

Every exported line ends up in exactly one place: its raw_phi.fhir_* table or
raw_phi.fhir_quarantine, with the rule that sent it there. Lines are quarantined in two stages:

- While flattening (ingest.raw_load): a line that is not a readable resource of its type
  (``RejectedResourceError`` rules) or repeats an id already loaded (``duplicate_id``).
- After loading, by set-based rules over the loaded rows, in order, so a resource moved by one
  rule is no longer there for the rules after it:

  1. ``death_before_birth`` (DQ-05): a Patient deceased before its birth date.
  2. ``missing_patient`` and ``orphan_patient`` (DQ-04): a resource whose patient is absent
     or is not a loaded Patient of the same source.
  3. ``encounter_end_before_start`` (DQ-05).
  4. ``event_before_birth`` (DQ-05): a resource dated before its patient's birth date.
  5. ``orphan_encounter`` (DQ-04): an encounter reference that does not resolve to a loaded
     Encounter of the same source.

  References resolve against what was loaded, not what was exported, so quarantining a
  Patient or an Encounter also quarantines what points to it: downstream never sees a
  dangling reference. Dates are compared by day with one day of slack: a birth date is a
  local date and an event an instant in UTC, so only an event more than a day before the
  birth date is certainly before birth.

Accounting then records, per resource type, exported lines, raw rows (in its typed table, or in
raw_phi.fhir_other_resource for a type without one) and quarantined rows in
ops.resource_accounting; the run fails unless they balance (DQ-03).
"""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

import psycopg
from psycopg import sql
from psycopg.rows import TupleRow

from ingest.flatten import SPECS

Conn = psycopg.Connection[TupleRow]

QUARANTINE = sql.Identifier("raw_phi", "fhir_quarantine")
QUARANTINE_COLUMNS = (
    "source",
    "run_id",
    "resource_type",
    "resource_id",
    "rule",
    "detail",
    "landing_key",
    "line_number",
    "content",
)
PATIENT = sql.Identifier("raw_phi", "fhir_patient")
ENCOUNTER = sql.Identifier("raw_phi", "fhir_encounter")
# The date of each clinical resource that must not be before its patient's birth.
EVENT_COLUMN = {
    "Encounter": "start_at",
    "Condition": "onset_at",
    "Observation": "effective_at",
    "MedicationRequest": "authored_at",
    "Procedure": "performed_start",
    "Immunization": "occurrence_at",
    "DocumentReference": "document_at",
}


@dataclass(frozen=True, slots=True)
class Rejected:
    """A line quarantined while flattening."""

    resource_type: str
    resource_id: str | None
    rule: str
    detail: str
    landing_key: str
    line_number: int
    content: str


@dataclass(frozen=True, slots=True)
class Accounting:
    """One resource type of a run, as recorded in ops.resource_accounting."""

    resource_type: str
    exported_lines: int
    raw_rows: int
    quarantined_rows: int

    @property
    def matched(self) -> bool:
        return self.exported_lines == self.raw_rows + self.quarantined_rows


@dataclass(frozen=True, slots=True)
class Rule:
    """A quarantine rule over loaded rows: rows of ``resource_type`` (alias ``t``) for which
    ``condition`` holds are moved to quarantine."""

    name: str
    resource_type: str
    condition: sql.Composable
    detail: str


def _table(resource_type: str) -> sql.Identifier:
    return sql.Identifier(*SPECS[resource_type].table.split("."))


def _clinical_types() -> list[str]:
    return [resource_type for resource_type in SPECS if resource_type != "Patient"]


def _before_birth(column: str) -> sql.Composable:
    return sql.SQL(
        "EXISTS (SELECT 1 FROM {patient} AS p WHERE p.source = t.source"
        " AND p.resource_id = t.patient_id"
        " AND ({column} AT TIME ZONE 'UTC')::date < p.birth_date - 1)"
    ).format(patient=PATIENT, column=sql.Identifier("t", column))


def rules() -> list[Rule]:
    """The post-load rules in the order they run."""
    clinical = _clinical_types()
    found: list[Rule] = [
        Rule(
            "death_before_birth",
            "Patient",
            sql.SQL("(t.deceased_at AT TIME ZONE 'UTC')::date < t.birth_date - 1"),
            "deceasedDateTime more than a day before birthDate",
        )
    ]
    found += [
        Rule("missing_patient", resource_type, sql.SQL("t.patient_id IS NULL"), "no patient")
        for resource_type in clinical
    ]
    found += [
        Rule(
            "orphan_patient",
            resource_type,
            sql.SQL(
                "NOT EXISTS (SELECT 1 FROM {patient} AS p"
                " WHERE p.source = t.source AND p.resource_id = t.patient_id)"
            ).format(patient=PATIENT),
            "patient is not a loaded Patient of this source",
        )
        for resource_type in clinical
    ]
    found.append(
        Rule(
            "encounter_end_before_start",
            "Encounter",
            sql.SQL("t.end_at < t.start_at"),
            "period.end before period.start",
        )
    )
    found += [
        Rule(
            "event_before_birth",
            resource_type,
            _before_birth(EVENT_COLUMN[resource_type]),
            f"{EVENT_COLUMN[resource_type]} more than a day before the patient's birthDate",
        )
        for resource_type in clinical
    ]
    found += [
        Rule(
            "orphan_encounter",
            resource_type,
            sql.SQL(
                "t.encounter_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM {encounter} AS e"
                " WHERE e.source = t.source AND e.resource_id = t.encounter_id)"
            ).format(encounter=ENCOUNTER),
            "encounter is not a loaded Encounter of this source",
        )
        for resource_type in clinical
        if "encounter_id" in SPECS[resource_type].columns
    ]
    return found


_MOVE = sql.SQL(
    """
    WITH moved AS (
        DELETE FROM {table} AS t
        WHERE t.source = %(source)s AND ({condition})
        RETURNING t.run_id, t.resource_id, t.resource
    )
    INSERT INTO {quarantine} (source, run_id, resource_type, resource_id, rule, detail, content)
    SELECT %(source)s, run_id, %(resource_type)s, resource_id, %(rule)s, %(detail)s,
           resource::text
    FROM moved
    """
)


def apply_rules(conn: Conn, source: str) -> Counter[str]:
    """Move the source's rows that break a rule into quarantine; returns rows moved per rule."""
    moved = Counter[str]()
    for rule in rules():
        statement = _MOVE.format(
            table=_table(rule.resource_type), condition=rule.condition, quarantine=QUARANTINE
        )
        cursor = conn.execute(
            statement,
            {
                "source": source,
                "resource_type": rule.resource_type,
                "rule": rule.name,
                "detail": rule.detail,
            },
        )
        if cursor.rowcount > 0:
            moved[rule.name] += cursor.rowcount
    return moved


def copy_rejected(conn: Conn, source: str, run: str, rejected: Iterable[Rejected]) -> None:
    """Write lines rejected while flattening to quarantine."""
    copy_sql = sql.SQL("COPY {} ({}) FROM STDIN").format(
        QUARANTINE, sql.SQL(", ").join(map(sql.Identifier, QUARANTINE_COLUMNS))
    )
    with conn.cursor() as cur, cur.copy(copy_sql) as copy:
        for item in rejected:
            copy.write_row(
                (
                    source,
                    run,
                    item.resource_type,
                    item.resource_id,
                    item.rule,
                    item.detail,
                    item.landing_key,
                    item.line_number,
                    item.content.replace("\x00", "\\x00"),  # text cannot hold NUL
                )
            )


def record_accounting(
    conn: Conn, source: str, run: str, exported: Mapping[str, int]
) -> list[Accounting]:
    """Count raw and quarantined rows of the run per resource type and record them with the
    exported lines in ops.resource_accounting. Returns the recorded rows."""
    raw: dict[str, int] = {}
    for resource_type in SPECS:
        row = conn.execute(
            sql.SQL("SELECT count(*) FROM {} WHERE source = %s AND run_id = %s").format(
                _table(resource_type)
            ),
            (source, run),
        ).fetchone()
        raw[resource_type] = int(row[0]) if row else 0
    for resource_type, count in conn.execute(
        "SELECT resource_type, count(*) FROM raw_phi.fhir_other_resource"
        " WHERE source = %s AND run_id = %s GROUP BY resource_type",
        (source, run),
    ).fetchall():
        raw[str(resource_type)] = int(count)
    quarantined = {
        str(resource_type): int(count)
        for resource_type, count in conn.execute(
            sql.SQL(
                "SELECT resource_type, count(*) FROM {} WHERE source = %s AND run_id = %s"
                " GROUP BY resource_type"
            ).format(QUARANTINE),
            (source, run),
        ).fetchall()
    }
    types = sorted(set(exported) | {t for t, n in raw.items() if n} | set(quarantined))
    conn.execute(
        "DELETE FROM ops.resource_accounting WHERE source = %s AND run_id = %s", (source, run)
    )
    recorded = [
        Accounting(
            resource_type,
            int(exported.get(resource_type, 0)),
            raw.get(resource_type, 0),
            quarantined.get(resource_type, 0),
        )
        for resource_type in types
    ]
    for item in recorded:
        conn.execute(
            "INSERT INTO ops.resource_accounting (source, run_id, resource_type,"
            " exported_lines, raw_rows, quarantined_rows) VALUES (%s, %s, %s, %s, %s, %s)",
            (
                source,
                run,
                item.resource_type,
                item.exported_lines,
                item.raw_rows,
                item.quarantined_rows,
            ),
        )
    return recorded
