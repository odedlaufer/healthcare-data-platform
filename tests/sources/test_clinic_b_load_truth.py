"""FR-SRC3: the ground truth lands in truth.patient_links exactly, readable only by engineer."""

from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import errors
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn
from sources.clinic_b.generate import TruthLink
from sources.clinic_b.io import write_truth
from sources.clinic_b.load_truth import load
from sources.clinic_b.noise import Noise, NoiseKind

pytestmark = pytest.mark.integration

Conn = psycopg.Connection[TupleRow]


@pytest.fixture(scope="module")
def conn() -> Iterator[Conn]:
    with psycopg.connect(warehouse_dsn(), autocommit=True) as connection:
        yield connection


def _truth_file(tmp_path: Path, links: list[TruthLink]) -> Path:
    path = tmp_path / "truth_patient_links.csv"
    write_truth(path, links)
    return path


def test_loads_every_row_with_nulls_and_noise(conn: Conn, tmp_path: Path) -> None:
    typo = Noise(NoiseKind.TYPO, "family_name", "O'Keefe", "O'Keefw")
    path = _truth_file(
        tmp_path, [TruthLink("CB000001", "hospital-a-1", (typo,)), TruthLink("CB000002", None, ())]
    )
    with conn.transaction(force_rollback=True):
        assert load(conn, path) == 2
        rows = conn.execute(
            "SELECT clinic_b_mrn, hospital_a_patient_id, noise->0->>'before', "
            "jsonb_array_length(noise) FROM truth.patient_links ORDER BY 1"
        ).fetchall()
    assert rows == [("CB000001", "hospital-a-1", "O'Keefe", 1), ("CB000002", None, None, 0)]


def test_a_hospital_a_patient_can_be_linked_only_once(conn: Conn, tmp_path: Path) -> None:
    path = _truth_file(
        tmp_path, [TruthLink("CB000001", "same", ()), TruthLink("CB000002", "same", ())]
    )
    with pytest.raises(errors.UniqueViolation), conn.transaction(force_rollback=True):
        load(conn, path)


def test_rejects_a_file_with_other_columns(conn: Conn, tmp_path: Path) -> None:
    path = tmp_path / "bad.csv"
    path.write_text("mrn,patient\nCB000001,x\n")
    with pytest.raises(ValueError, match="unexpected columns"):
        load(conn, path)


@pytest.mark.parametrize("role", ["steward", "analyst", "researcher", "census_viewer"])
def test_only_engineer_can_read_the_truth(conn: Conn, role: str) -> None:
    row = conn.execute(
        "SELECT has_table_privilege(%s, 'truth.patient_links', 'SELECT')", (role,)
    ).fetchone()
    assert row == (False,)
