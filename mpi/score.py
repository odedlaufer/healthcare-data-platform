"""Score patient matching against the ground truth and record it in ops (FR-MPI6, DQ-07).

Matching never reads truth.patient_links; only this step does, after the run, to measure it.
The links scored are the Clinic B records the run linked to a Hospital A patient (automatically
or by a steward), compared with the Hospital A patient each Clinic B record really is:

- precision: correct links over all links made;
- recall: correct links over the true pairs (Clinic B patients who exist only in Clinic B are
  not pairs, and linking one of them costs precision);
- true pairs in review: found by the model but left for a steward, so not yet in recall;
- recall by noise kind: the true pairs carrying each kind of noise the generator applied
  (``none`` for clean ones) and how many were linked, which shows what the model misses.

DQ-07 needs precision >= 0.99 and recall >= 0.95. The score is recorded in ops.match_score
(counts only, no identifiers) with the noise level and seed Clinic B was generated with, so
`make mpi-sweep` can report results across noise levels and seeds (PRD risk: thresholds
overfit to the injected noise). ``--gate`` exits 1 when DQ-07 fails, after recording.

Usage (normally through `make mpi-score`, `make mpi-sweep`):
    uv run python -m mpi.score --noise-level medium --seed 20261103 [--gate]
    uv run python -m mpi.score --report
"""

import argparse
import json
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import psycopg
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from hdp_env import warehouse_dsn

Conn = psycopg.Connection[TupleRow]

DQ07_PRECISION = 0.99
DQ07_RECALL = 0.95
NOISE_LEVELS = ("low", "medium", "high")
GOLDEN_PREFIX = "hospital_a/"


@dataclass(frozen=True, slots=True)
class TruthRow:
    clinic_b_id: str
    hospital_a_id: str | None  # None: the patient exists only in Clinic B
    noise_kinds: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Score:
    true_pairs: int
    predicted: int
    correct: int
    true_pairs_in_review: int
    review_queue: int
    by_noise: dict[str, dict[str, int]] = field(default_factory=dict)

    @property
    def precision(self) -> float | None:
        return self.correct / self.predicted if self.predicted else None

    @property
    def recall(self) -> float | None:
        return self.correct / self.true_pairs if self.true_pairs else None

    @property
    def passed(self) -> bool:
        """DQ-07. With no links or no true pairs there is nothing to pass on."""
        precision, recall = self.precision, self.recall
        return (
            precision is not None
            and recall is not None
            and precision >= DQ07_PRECISION
            and recall >= DQ07_RECALL
        )


def score(
    links: Mapping[str, str], truth: Iterable[TruthRow], reviews: Iterable[tuple[str, str]]
) -> Score:
    """Score the links (Clinic B id to Hospital A id) and the review queue (Hospital A id,
    Clinic B id) against the ground truth."""
    pairs = [row for row in truth if row.hospital_a_id is not None]
    true_of = {row.clinic_b_id: row.hospital_a_id for row in pairs}
    correct = {b for b, a in links.items() if true_of.get(b) == a}
    queued = set(reviews)
    by_noise: dict[str, dict[str, int]] = defaultdict(lambda: {"pairs": 0, "linked": 0})
    for row in pairs:
        for kind in row.noise_kinds or ("none",):
            by_noise[kind]["pairs"] += 1
            by_noise[kind]["linked"] += row.clinic_b_id in correct
    return Score(
        true_pairs=len(pairs),
        predicted=len(links),
        correct=len(correct),
        true_pairs_in_review=sum((row.hospital_a_id, row.clinic_b_id) in queued for row in pairs),
        review_queue=len(queued),
        by_noise=dict(sorted(by_noise.items())),
    )


# The warehouse -----------------------------------------------------------------------------


def read_run(conn: Conn) -> str:
    """The run that built the current golden persons."""
    runs = conn.execute("SELECT DISTINCT run_id FROM mpi.person_links").fetchall()
    if len(runs) != 1:
        raise RuntimeError(
            f"expected the links of one match run, found {len(runs)}: run make mpi-match"
        )
    run: str = runs[0][0]
    return run


def read_links(conn: Conn) -> dict[str, str]:
    rows = conn.execute(
        "SELECT source_id, substr(golden_id, %s) FROM mpi.person_links"
        " WHERE source = 'clinic_b' AND decided_by IN ('auto', 'steward')"
        " AND starts_with(golden_id, %s)",
        (len(GOLDEN_PREFIX) + 1, GOLDEN_PREFIX),
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def read_truth(conn: Conn) -> list[TruthRow]:
    rows = conn.execute(
        "SELECT clinic_b_mrn, hospital_a_patient_id,"
        " ARRAY(SELECT DISTINCT e ->> 'kind' FROM jsonb_array_elements(noise) AS e ORDER BY 1)"
        " FROM truth.patient_links ORDER BY clinic_b_mrn"
    ).fetchall()
    return [TruthRow(row[0], row[1], tuple(row[2])) for row in rows]


def read_reviews(conn: Conn, run: str) -> list[tuple[str, str]]:
    rows = conn.execute(
        "SELECT hospital_a_id, clinic_b_id FROM mpi.match_review WHERE run_id = %s", (run,)
    ).fetchall()
    return [(row[0], row[1]) for row in rows]


def record(conn: Conn, run: str, result: Score, noise_level: str | None, seed: int | None) -> bool:
    """Record (or replace) the run's score. Returns DQ-07 as the database computes it."""
    row = conn.execute(
        "INSERT INTO ops.match_score (run_id, noise_level, seed, true_pairs, predicted, correct,"
        " true_pairs_in_review, review_queue, by_noise) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (run_id) DO UPDATE SET noise_level = EXCLUDED.noise_level,"
        " seed = EXCLUDED.seed, true_pairs = EXCLUDED.true_pairs,"
        " predicted = EXCLUDED.predicted, correct = EXCLUDED.correct,"
        " true_pairs_in_review = EXCLUDED.true_pairs_in_review,"
        " review_queue = EXCLUDED.review_queue, by_noise = EXCLUDED.by_noise,"
        " scored_at = now() RETURNING dq07_passed",
        (
            run,
            noise_level,
            seed,
            result.true_pairs,
            result.predicted,
            result.correct,
            result.true_pairs_in_review,
            result.review_queue,
            Jsonb(result.by_noise),
        ),
    ).fetchone()
    if row is None:
        raise RuntimeError(f"recording the score of run {run} returned nothing")
    passed: bool = row[0]
    return passed


def score_current(conn: Conn, noise_level: str | None, seed: int | None) -> dict[str, Any]:
    """Score the current golden persons and record it, inside the caller's transaction."""
    conn.execute("SET LOCAL ROLE engineer")
    run = read_run(conn)
    result = score(read_links(conn), read_truth(conn), read_reviews(conn, run))
    passed = record(conn, run, result, noise_level, seed)
    conn.execute("RESET ROLE")
    return {
        "run": run,
        "noise_level": noise_level,
        "seed": seed,
        "true_pairs": result.true_pairs,
        "predicted": result.predicted,
        "correct": result.correct,
        "precision": result.precision,
        "recall": result.recall,
        "true_pairs_in_review": result.true_pairs_in_review,
        "review_queue": result.review_queue,
        "dq07_passed": passed,
        "by_noise": result.by_noise,
    }


def report(conn: Conn) -> list[str]:
    """The latest score per noise level and seed, as lines of a table."""
    rows: Sequence[TupleRow] = conn.execute(
        "SELECT noise_level, seed, run_id, true_pairs, predicted, correct, precision, recall,"
        " true_pairs_in_review, review_queue, dq07_passed, by_noise FROM ("
        "  SELECT DISTINCT ON (noise_level, seed) * FROM ops.match_score"
        "  ORDER BY noise_level, seed, scored_at DESC) latest"
        " ORDER BY array_position(%s::text[], noise_level), seed",
        (list(NOISE_LEVELS),),
    ).fetchall()
    lines = [
        f"{'noise':<7}{'seed':>10}  {'run':<17}{'pairs':>6}{'links':>6}{'right':>6}"
        f"{'precision':>10}{'recall':>8}{'in review':>10}{'queue':>6}  DQ-07  recall by noise"
    ]
    for row in rows:
        noise = "  ".join(f"{kind} {v['linked']}/{v['pairs']}" for kind, v in row[11].items())
        lines.append(
            f"{row[0] or '-':<7}{row[1] if row[1] is not None else '-':>10}  {row[2]:<17}"
            f"{row[3]:>6}{row[4]:>6}{row[5]:>6}{_ratio(row[6]):>10}{_ratio(row[7]):>8}"
            f"{row[8]:>10}{row[9]:>6}  {'pass' if row[10] else 'FAIL':<5}  {noise}"
        )
    return lines


def _ratio(value: float | None) -> str:
    return "-" if value is None else f"{value:.4f}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--noise-level", choices=NOISE_LEVELS, help="Clinic B's noise level")
    parser.add_argument("--seed", type=int, help="Clinic B's generator seed")
    parser.add_argument("--gate", action="store_true", help="exit 1 when DQ-07 fails")
    parser.add_argument("--report", action="store_true", help="print the scores and exit")
    args = parser.parse_args(argv)
    with psycopg.connect(warehouse_dsn()) as conn:
        if args.report:
            conn.execute("SET ROLE engineer")
            print("\n".join(report(conn)))
            return 0
        result = score_current(conn, args.noise_level, args.seed)
    print(json.dumps(result, indent=2))
    if args.gate and not result["dq07_passed"]:
        print(
            f"DQ-07 failed: needs precision >= {DQ07_PRECISION} and recall >= {DQ07_RECALL}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
