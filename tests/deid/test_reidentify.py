"""Re-identification on legal request (runbook): steward only, recorded with its case, and it
discloses source record numbers, never demographics."""

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from deid import reidentify
from hdp_env import warehouse_dsn

PERSON = "0123456789abcdef0123456789abcdef"


class FakeConn:
    def __init__(self, rows: list[tuple[str, str, str | None]]) -> None:
        self.rows = rows
        self.statements: list[tuple[str, Any]] = []

    def execute(self, query: str, params: Any = None) -> "FakeConn":
        self.statements.append((query, params))
        return self

    def fetchall(self) -> list[tuple[str, str, str | None]]:
        return self.rows


def _run(conn: FakeConn, **overrides: str) -> dict[str, Any]:
    args = {
        "person": PERSON,
        "case": "LR-2026-014",
        "requested_by": "Court order 55",
        "approved_by": "Privacy officer",
    } | overrides
    return reidentify.reidentify(conn, **args)  # type: ignore[arg-type]


def test_the_lookup_runs_as_the_steward_and_is_recorded() -> None:
    conn = FakeConn([("hospital_a", "p1", "MRN-1"), ("clinic_b", "CB-9", "CB-9")])
    result = _run(conn)
    assert conn.statements[0][0] == "SET LOCAL ROLE steward"
    assert conn.statements[1] == (reidentify.LOOKUP, (PERSON,))
    insert, params = conn.statements[2]
    assert insert.startswith("INSERT INTO audit.reidentification")
    assert params == ("LR-2026-014", "Court order 55", "Privacy officer", PERSON, 2)
    assert result["records"] == [
        {"source": "hospital_a", "source_id": "p1", "record_number": "MRN-1"},
        {"source": "clinic_b", "source_id": "CB-9", "record_number": "CB-9"},
    ]


def test_only_record_numbers_are_selected() -> None:
    selected = reidentify.LOOKUP.split(" FROM ")[0]
    for column in ("name", "birth", "address", "phone", "postal", "city"):
        assert column not in selected


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"person": "not-a-pseudonym"}, "32 lower-case hex"),
        ({"person": PERSON.upper()}, "32 lower-case hex"),
        ({"case": "  "}, "needs a case"),
        ({"approved_by": "Court order 55"}, "approver must not be the requester"),
    ],
)
def test_a_request_without_its_paperwork_is_refused(
    overrides: dict[str, str], message: str
) -> None:
    conn = FakeConn([])
    with pytest.raises(ValueError, match=message):
        _run(conn, **overrides)
    assert conn.statements == []


@pytest.fixture
def warehouse() -> Iterator[psycopg.Connection[Any]]:
    with psycopg.connect(warehouse_dsn()) as conn:
        yield conn
        conn.rollback()


@pytest.mark.integration
def test_a_cdm_person_resolves_to_their_source_records(
    warehouse: psycopg.Connection[Any],
) -> None:
    row = warehouse.execute(
        "SELECT left(m.person_key, 32) FROM deid.person_map m"
        " JOIN mpi.person_links l USING (golden_id) WHERE l.source = 'hospital_a' LIMIT 1"
    ).fetchone()
    if row is None:
        pytest.skip("no Hospital A person in the warehouse")
    result = reidentify.reidentify(warehouse, row[0], "test", "pytest", "pytest-approver")
    assert any(r["source"] == "hospital_a" and r["record_number"] for r in result["records"])
    recorded = warehouse.execute(
        "SELECT records_disclosed FROM audit.reidentification WHERE person_source_value = %s"
        " AND case_ref = 'test'",
        (row[0],),
    ).fetchone()
    assert recorded == (len(result["records"]),)


@pytest.mark.integration
def test_only_the_steward_reads_the_person_map_besides_its_owner(
    warehouse: psycopg.Connection[Any],
) -> None:
    for role in ("analyst", "researcher", "engineer"):
        allowed = warehouse.execute(
            "SELECT has_table_privilege(%s, 'deid.person_map', 'SELECT')", (role,)
        ).fetchone()
        assert allowed == (role == "engineer",)
