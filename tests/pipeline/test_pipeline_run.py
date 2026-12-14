"""The CI pipeline run's assertions (PRD 8.4, pipeline.yml): after a 200-patient Synthea
Hospital A and its Clinic B have gone through ingest, the patient index, de-identification,
the dbt build and the leak scan, every count balances and nothing identifying leaked.

Run by `make ci-pipeline`, after the run it describes; never against a real warehouse."""

from typing import Any

import psycopg
import pytest

from hdp_env import warehouse_dsn

pytestmark = pytest.mark.pipeline


@pytest.fixture(scope="module")
def conn() -> Any:
    with psycopg.connect(warehouse_dsn(), autocommit=True) as connection:
        yield connection


def _rows(conn: Any, query: str) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in conn.execute(query).fetchall()]


def test_every_exported_line_is_a_raw_row_or_quarantined(conn: Any) -> None:
    """FR-ING4: exported = raw + quarantined, per resource type, for the export just loaded."""
    rows = _rows(
        conn,
        "SELECT resource_type, exported_lines, matched FROM ops.resource_accounting"
        " WHERE source = 'hospital_a' AND run_id = (SELECT max(run_id) FROM"
        " ops.resource_accounting WHERE source = 'hospital_a')",
    )
    assert {r[0] for r in rows} >= {"Patient", "Encounter", "Condition", "Observation"}
    assert all(r[1] > 0 for r in rows if r[0] == "Patient")
    assert [r[0] for r in rows if not r[2]] == []


def test_the_patient_index_links_both_sources(conn: Any) -> None:
    sources = dict(_rows(conn, "SELECT source, count(*) FROM mpi.person_links GROUP BY 1"))
    assert sources.get("hospital_a", 0) >= 200
    assert sources.get("clinic_b", 0) > 0


def test_de_identification_accounts_for_every_raw_row(conn: Any) -> None:
    """FR-DE: raw = de-identified + no person, and every date shifted, per table."""
    rows = _rows(
        conn,
        "SELECT table_name, matched FROM ops.deid_accounting"
        " WHERE run_id = (SELECT max(run_id) FROM ops.deid_accounting)",
    )
    assert rows
    assert [r[0] for r in rows if not r[1]] == []


def test_the_cdm_holds_every_de_identified_person(conn: Any) -> None:
    ((persons, deid),) = _rows(
        conn, "SELECT (SELECT count(*) FROM cdm.person), (SELECT count(*) FROM deid.person)"
    )
    assert persons == deid > 0


def test_no_phi_leaked_and_every_planted_value_was_scrubbed(conn: Any) -> None:
    """DQ-08: the last full scan found nothing, the planted PHI included."""
    (row,) = _rows(
        conn,
        "SELECT findings, planted_values, planted_found, dq08_passed FROM ops.phi_scan"
        " ORDER BY scanned_at DESC LIMIT 1",
    )
    findings, planted, found, passed = row
    assert (findings, found, passed) == (0, 0, True)
    assert planted > 0
