"""GOV-2 and GOV-3 against the live warehouse: a role restricted to Hospital A sees only its
rows in deid and the CDM; analysts see every row but the masked person and notes; the steward
sees them unmasked. Every test runs in a transaction that is rolled back."""

import os
from collections.abc import Iterator
from typing import Any, LiteralString

import psycopg
import pytest
from psycopg.rows import TupleRow

from hdp_env import secret

pytestmark = pytest.mark.integration

Conn = psycopg.Connection[TupleRow]


def _dsn() -> str:
    url = os.environ.get("HDP_DATABASE_URL")
    if url:
        return url
    password = secret("POSTGRES_PASSWORD")
    return f"postgresql://hdp_admin:{password}@127.0.0.1:45432/healthcare"


@pytest.fixture
def conn() -> Iterator[Conn]:
    with psycopg.connect(_dsn()) as connection:
        yield connection
        connection.rollback()


def _as(conn: Conn, role: LiteralString, query: LiteralString) -> list[tuple[Any, ...]]:
    """Run ``query`` as ``role``; an error aborts the transaction, which ends the role too."""
    conn.execute("SET LOCAL ROLE " + role)
    rows = [tuple(row) for row in conn.execute(query).fetchall()]
    conn.execute("RESET ROLE")
    return rows


def test_a_restricted_analyst_is_an_analyst(conn: Conn) -> None:
    """Migration 033: the membership survives a rollback and re-apply of every migration."""
    member = conn.execute(
        "SELECT pg_has_role('analyst_hospital_a', 'analyst', 'MEMBER')"
    ).fetchone()
    assert member == (True,)


def test_a_restricted_analyst_sees_only_its_sources_rows(conn: Conn) -> None:
    assert _as(conn, "analyst_hospital_a", "SELECT DISTINCT source FROM deid.encounter") in (
        [("hospital_a",)],
        [],
    )
    assert _as(
        conn, "analyst_hospital_a", "SELECT DISTINCT care_site_source_value FROM cdm.care_site"
    ) in ([("hospital_a",)], [])
    hidden = _as(
        conn,
        "analyst_hospital_a",
        "SELECT count(*) FROM cdm.measurement m"
        " JOIN cdm.visit_occurrence v USING (visit_occurrence_id)"
        " JOIN cdm.care_site c ON c.care_site_id = v.care_site_id"
        " WHERE c.care_site_source_value <> 'hospital_a'",
    )
    assert hidden == [(0,)]


def test_a_restricted_analyst_sees_fewer_rows_than_an_analyst(conn: Conn) -> None:
    query: LiteralString = (
        "SELECT (SELECT count(*) FROM cdm.visit_occurrence),"
        " (SELECT count(*) FROM cdm.person), (SELECT count(*) FROM deid.encounter)"
    )
    everyone = _as(conn, "analyst", query)[0]
    restricted = _as(conn, "analyst_hospital_a", query)[0]
    admin = tuple(conn.execute(query).fetchone() or ())
    assert everyone == admin
    assert all(r <= e for r, e in zip(restricted, everyone, strict=True))
    mimic_visits = conn.execute(
        "SELECT count(*) FROM cdm.visit_occurrence v JOIN cdm.care_site c USING (care_site_id)"
        " WHERE c.care_site_source_value = 'mimic'"
    ).fetchone()
    assert mimic_visits is not None
    assert restricted[0] == everyone[0] - mimic_visits[0]


def test_analysts_read_the_person_and_notes_masked(conn: Conn) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _as(conn, "analyst", "SELECT zip3 FROM deid.person LIMIT 1")
    conn.rollback()
    rows = _as(
        conn,
        "analyst",
        "SELECT count(*) FILTER (WHERE zip3 IS NOT NULL),"
        " count(*) FILTER (WHERE extract(doy FROM birth_date) <> 1),"
        " (SELECT count(*) FROM deid.document_reference_masked WHERE note_text IS NOT NULL)"
        " FROM deid.person_masked",
    )
    assert rows == [(0, 0, 0)]


def test_the_steward_reads_them_unmasked(conn: Conn) -> None:
    masked = _as(conn, "steward", "SELECT count(zip3) FROM deid.person_masked")
    base = conn.execute("SELECT count(zip3) FROM deid.person").fetchone()
    assert masked == [tuple(base or ())]
