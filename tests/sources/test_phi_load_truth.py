"""FR-SRC4: the planted-PHI answer key lands in truth.injected_phi exactly, readable only by
engineer."""

from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import errors
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn
from sources.phi.hapi import TRUTH_COLUMNS
from sources.phi.load_truth import load

pytestmark = pytest.mark.integration

Conn = psycopg.Connection[TupleRow]
HEADER = ",".join(TRUTH_COLUMNS)


@pytest.fixture(scope="module")
def conn() -> Iterator[Conn]:
    with psycopg.connect(warehouse_dsn(), autocommit=True) as connection:
        yield connection


def _file(tmp_path: Path, *rows: str) -> Path:
    path = tmp_path / "truth_injected_phi.csv"
    path.write_text("\n".join([HEADER, *rows]) + "\n")
    return path


def test_loads_every_value(conn: Conn, tmp_path: Path) -> None:
    path = _file(
        tmp_path,
        "doc-1,p-1,name,Wei Chen,10,18",
        'doc-1,p-1,date,"March 09, 2024",40,54',
        "doc-2,p-2,mrn,HA-0000042,0,10",
    )
    with conn.transaction(force_rollback=True):
        assert load(conn, path) == 3
        rows = conn.execute(
            "SELECT document_id, kind, value FROM truth.injected_phi ORDER BY 1, start_offset"
        ).fetchall()
    assert rows == [
        ("doc-1", "name", "Wei Chen"),
        ("doc-1", "date", "March 09, 2024"),
        ("doc-2", "mrn", "HA-0000042"),
    ]


@pytest.mark.parametrize(
    ("row", "error"),
    [
        ("doc-1,p-1,name,Wei Chen,10,19", errors.CheckViolation),
        ("doc-1,p-1,ssn,123-45-6789,0,11", errors.CheckViolation),
        ("doc-1,p-1,phone,,0,0", errors.NotNullViolation),
    ],
)
def test_rejects_inconsistent_rows(
    conn: Conn, tmp_path: Path, row: str, error: type[Exception]
) -> None:
    with pytest.raises(error), conn.transaction(force_rollback=True):
        load(conn, _file(tmp_path, row))


def test_one_value_per_position(conn: Conn, tmp_path: Path) -> None:
    path = _file(tmp_path, "doc-1,p-1,mrn,MR000001,0,8", "doc-1,p-1,mrn,MR000002,0,8")
    with pytest.raises(errors.UniqueViolation), conn.transaction(force_rollback=True):
        load(conn, path)


@pytest.mark.parametrize("role", ["steward", "analyst", "researcher", "census_viewer"])
def test_only_engineer_can_read_the_answer_key(conn: Conn, role: str) -> None:
    row = conn.execute(
        "SELECT has_table_privilege(%s, 'truth.injected_phi', 'SELECT')", (role,)
    ).fetchone()
    assert row == (False,)
