"""Re-identify a CDM person on legal request: steward only, recorded (runbook).

The request names the person by their CDM ``person_source_value`` (the first 32 hex digits of
the pseudonym, which the analyst or researcher asking can see). As the steward role, in one
transaction, this finds the golden person in deid.person_map (the steward-only link), the
source records linked to them in mpi.person_links and the record numbers those sources use,
and records the disclosure in audit.reidentification with the case, the requester and the
approver. It discloses source record numbers only, which the source organisation resolves to
the patient: no name, address or birth date.

Nothing else can re-identify: the HMAC key never reaches Postgres, and only the steward reads
deid.person_map. Every run is in the audit log as well (pgaudit, ADR-014).

Usage (see docs/runbook.md):
    uv run python -m deid.reidentify --person <32 hex> --case REF --requested-by NAME \
        --approved-by NAME
"""

import argparse
import json
import re
import sys
from typing import Any

import psycopg
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn

Conn = psycopg.Connection[TupleRow]
PSEUDONYM = re.compile(r"^[0-9a-f]{32}$")

LOOKUP = (
    "SELECT l.source, l.source_id, coalesce(p.mrn, c.mrn) AS mrn"
    " FROM deid.person_map m"
    " JOIN mpi.person_links l USING (golden_id)"
    " LEFT JOIN raw_phi.fhir_patient p ON p.source = l.source AND p.resource_id = l.source_id"
    " LEFT JOIN raw_phi.clinic_b_patient c ON l.source = 'clinic_b' AND c.mrn = l.source_id"
    " WHERE left(m.person_key, 32) = %s"
    " ORDER BY l.source, l.source_id"
)


def reidentify(
    conn: Conn, person: str, case: str, requested_by: str, approved_by: str
) -> dict[str, Any]:
    """The source records of one CDM person, recorded; inside the caller's transaction."""
    if not PSEUDONYM.match(person):
        raise ValueError("--person must be the CDM person_source_value: 32 lower-case hex digits")
    if not all(value.strip() for value in (case, requested_by, approved_by)):
        raise ValueError("a re-identification needs a case, a requester and an approver")
    if requested_by.strip() == approved_by.strip():
        raise ValueError("the approver must not be the requester")
    conn.execute("SET LOCAL ROLE steward")
    rows = conn.execute(LOOKUP, (person,)).fetchall()
    conn.execute(
        "INSERT INTO audit.reidentification (case_ref, requested_by, approved_by,"
        " person_source_value, records_disclosed) VALUES (%s, %s, %s, %s, %s)",
        (case.strip(), requested_by.strip(), approved_by.strip(), person, len(rows)),
    )
    return {
        "case": case.strip(),
        "person_source_value": person,
        "records": [{"source": s, "source_id": i, "record_number": m} for s, i, m in rows],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--person", required=True, help="the CDM person_source_value")
    parser.add_argument("--case", required=True, help="the legal request's reference")
    parser.add_argument("--requested-by", required=True)
    parser.add_argument("--approved-by", required=True)
    args = parser.parse_args(argv)
    try:
        with psycopg.connect(warehouse_dsn()) as conn:
            result = reidentify(conn, args.person, args.case, args.requested_by, args.approved_by)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["records"] else 1


if __name__ == "__main__":
    sys.exit(main())
