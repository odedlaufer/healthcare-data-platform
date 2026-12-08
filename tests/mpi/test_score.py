"""FR-MPI6 and DQ-07: matching is scored against the ground truth and recorded in ops."""

from collections.abc import Iterator

import psycopg
import pytest
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn
from mpi.score import Score, TruthRow, main, report, score, score_current

TRUTH = [
    TruthRow("b1", "a1", ("typo",)),
    TruthRow("b2", "a2", ()),
    TruthRow("b3", "a3", ("nickname", "typo")),
    TruthRow("b4", None, ("typo",)),  # only in Clinic B
]


def test_a_perfect_match_scores_one() -> None:
    result = score({"b1": "a1", "b2": "a2", "b3": "a3"}, TRUTH, [])
    assert (result.true_pairs, result.predicted, result.correct) == (3, 3, 3)
    assert (result.precision, result.recall, result.passed) == (1.0, 1.0, True)


def test_patients_only_in_clinic_b_are_not_pairs_and_linking_one_costs_precision() -> None:
    result = score({"b1": "a1", "b2": "a2", "b3": "a3", "b4": "a9"}, TRUTH, [])
    assert result.true_pairs == 3
    assert (result.predicted, result.correct) == (4, 3)
    assert result.precision == 0.75
    assert result.recall == 1.0
    assert not result.passed


def test_a_wrong_hospital_a_patient_is_not_correct() -> None:
    result = score({"b1": "a2"}, TRUTH, [])
    assert (result.predicted, result.correct, result.precision) == (1, 0, 0.0)


def test_true_pairs_in_review_are_counted_but_not_recalled() -> None:
    result = score({"b1": "a1"}, TRUTH, [("a2", "b2"), ("a3", "b2"), ("a9", "b4")])
    assert (result.true_pairs_in_review, result.review_queue) == (1, 3)
    assert result.recall == pytest.approx(1 / 3)


def test_recall_by_noise_kind_counts_a_pair_under_each_of_its_kinds() -> None:
    result = score({"b1": "a1", "b2": "a2"}, TRUTH, [])
    assert result.by_noise == {
        "nickname": {"pairs": 1, "linked": 0},
        "none": {"pairs": 1, "linked": 1},
        "typo": {"pairs": 2, "linked": 1},
    }


@pytest.mark.parametrize(
    ("predicted", "correct", "true_pairs", "passed"),
    [
        (100, 99, 100, True),  # precision 0.99, recall 0.99
        (100, 98, 100, False),  # precision 0.98
        (95, 95, 100, True),  # recall exactly 0.95
        (94, 94, 100, False),  # recall 0.94
        (0, 0, 100, False),  # nothing linked
        (0, 0, 0, False),  # nothing to score
    ],
)
def test_dq07_thresholds(predicted: int, correct: int, true_pairs: int, passed: bool) -> None:
    assert Score(true_pairs, predicted, correct, 0, 0).passed is passed


def test_main_rejects_an_unknown_noise_level() -> None:
    with pytest.raises(SystemExit):
        main(["--noise-level", "extreme"])


# Integration: needs make mpi-match ----------------------------------------------------------


@pytest.fixture
def conn() -> Iterator[psycopg.Connection[TupleRow]]:
    with (
        psycopg.connect(warehouse_dsn()) as connection,
        connection.transaction(force_rollback=True),
    ):
        yield connection


@pytest.mark.integration
def test_scoring_the_current_match_records_it_in_ops(conn: psycopg.Connection[TupleRow]) -> None:
    result = score_current(conn, "medium", 1)
    row = conn.execute(
        "SELECT noise_level, seed, true_pairs, predicted, correct, precision, recall, dq07_passed"
        " FROM ops.match_score WHERE run_id = %s",
        (result["run"],),
    ).fetchone()
    assert row is not None
    assert row[:5] == ("medium", 1, result["true_pairs"], result["predicted"], result["correct"])
    assert row[5] == pytest.approx(result["precision"])
    assert row[6] == pytest.approx(result["recall"])
    expected = Score(result["true_pairs"], result["predicted"], result["correct"], 0, 0).passed
    assert row[7] is expected  # the database's DQ-07 agrees with the code's
    truth_pairs = conn.execute(
        "SELECT count(*) FROM truth.patient_links WHERE hospital_a_patient_id IS NOT NULL"
    ).fetchone()
    assert truth_pairs == (result["true_pairs"],)
    conn.execute("SET LOCAL ROLE engineer")
    assert any(result["run"] in line for line in report(conn))


@pytest.mark.integration
@pytest.mark.parametrize("role", ["steward", "analyst", "researcher"])
def test_match_scores_are_not_readable_outside_engineering(
    conn: psycopg.Connection[TupleRow], role: str
) -> None:
    row = conn.execute(
        "SELECT has_table_privilege(%s, 'ops.match_score', 'SELECT')", (role,)
    ).fetchone()
    assert row == (False,)
