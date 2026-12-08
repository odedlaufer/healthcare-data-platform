"""Link Hospital A and Clinic B patients into golden persons with Splink (FR-MPI2 to FR-MPI5).

The model links the standardised records in mpi.person_record (FR-MPI1) across the two sources
with Splink 5 on in-process DuckDB:

- Blocking (FR-MPI2): birth year with the family name's Soundex; postcode with the given
  name's initial; phone. A pair is compared when any rule puts it in the same block.
- Comparisons: given name (exact, a shared nickname alias, Jaro-Winkler 0.92 and 0.80);
  family name (Jaro-Winkler 0.92 and 0.80); date of birth (exact, day and month swapped, the
  same day in another year, within a year); exact sex, postcode, street and phone. A missing
  value is neutral.
- Training without ground truth (FR-MPI3): the match prior from a deterministic rule, u
  probabilities from random sampling with a fixed seed, m probabilities from two
  expectation-maximisation sessions blocked on different fields so that every comparison is
  estimated.

Pairs scored at or above the review threshold are decided one to one, the most probable first
(FR-MPI4):

- At or above 0.99 a pair links automatically, unless the two records have different sex and
  birth years more than 2 apart (DQ-06): that pair goes to review instead.
- From 0.80 to 0.99, or when one of the records is already linked, the pair goes to the
  review queue, mpi.match_review.
- A steward's decision in mpi.steward_decision wins: a pair decided ``link`` is linked, one
  decided ``reject`` is neither linked nor queued again. Decisions survive every rebuild.

Every Hospital A patient anchors a golden person; a Clinic B record joins its linked Hospital
A record's golden person, or anchors its own. MIMIC's patients are not matched (no names or
addresses) and each anchors its own, so that de-identification can key every patient by
golden person. The run's thresholds, counts and trained model (m and u per comparison level)
are kept in mpi.match_run (FR-MPI5).

Usage (normally through `make mpi-match`):
    uv run python -m mpi.match
"""

import json
import sys
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import psycopg
import splink.comparison_level_library as cll
import splink.comparison_library as cl
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb
from splink import DuckDBAPI, Linker, SettingsCreator, block_on

from hdp_env import warehouse_dsn

Conn = psycopg.Connection[TupleRow]

AUTO_THRESHOLD = 0.99
REVIEW_THRESHOLD = 0.80
SEED = 20261208
LINKED_SOURCES = ("hospital_a", "clinic_b")
UNMATCHED_SOURCES = ("mimic",)

_SOUNDEX = {
    **dict.fromkeys("bfpv", "1"),
    **dict.fromkeys("cgjkqsxz", "2"),
    **dict.fromkeys("dt", "3"),
    "l": "4",
    **dict.fromkeys("mn", "5"),
    "r": "6",
}


def soundex(value: str | None) -> str | None:
    """American Soundex: the first letter and three digits (Robert and Rupert are R163)."""
    letters = [char for char in (value or "").lower() if "a" <= char <= "z"]
    if not letters:
        return None
    code = letters[0].upper()
    previous = _SOUNDEX.get(letters[0], "")
    for letter in letters[1:]:
        digit = _SOUNDEX.get(letter, "")
        if digit and digit != previous:
            code += digit
        if letter not in "hw":  # h and w do not separate letters with the same digit
            previous = digit
    return (code + "000")[:4]


# Records -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Record:
    """A standardised record, with the fields the model derives for blocking and comparing."""

    source: str
    source_id: str
    given_name: str | None
    given_aliases: list[str]
    family_name: str | None
    birth_year: int | None
    birth_month: int | None
    birth_day: int | None
    sex: str
    street: str | None
    postcode: str | None
    phone: str | None

    def for_splink(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "given_name": self.given_name,
            "given_initial": self.given_name[0] if self.given_name else None,
            "given_aliases": self.given_aliases,
            "family_name": self.family_name,
            "family_soundex": soundex(self.family_name),
            "birth_year": self.birth_year,
            "birth_month": self.birth_month,
            "birth_day": self.birth_day,
            "sex": self.sex,
            "street": self.street,
            "postcode": self.postcode,
            "phone": self.phone,
        }


def read_records(conn: Conn) -> list[Record]:
    rows = conn.execute(
        "SELECT source, source_id, given_name, given_aliases, family_name, birth_date, sex,"
        " street, postcode, phone FROM mpi.person_record ORDER BY source, source_id"
    ).fetchall()
    return [
        Record(
            source=row[0],
            source_id=row[1],
            given_name=row[2],
            given_aliases=list(row[3] or []),
            family_name=row[4],
            birth_year=row[5].year if row[5] else None,
            birth_month=row[5].month if row[5] else None,
            birth_day=row[5].day if row[5] else None,
            sex=row[6],
            street=row[7],
            postcode=row[8],
            phone=row[9],
        )
        for row in rows
    ]


# The model ---------------------------------------------------------------------------------


def settings() -> SettingsCreator:
    """The Splink settings: link only, blocking (FR-MPI2) and comparisons."""
    given_name = cl.CustomComparison(
        comparison_levels=[
            cll.NullLevel("given_name"),
            cll.ExactMatchLevel("given_name"),
            cll.ArrayIntersectLevel("given_aliases", min_intersection=1),
            cll.JaroWinklerLevel("given_name", 0.92),
            cll.JaroWinklerLevel("given_name", 0.80),
            cll.ElseLevel(),
        ],
        output_column_name="given_name",
        comparison_description="Given name: exact, nickname alias, Jaro-Winkler",
    )
    birth_date = cl.CustomComparison(
        comparison_levels=[
            cll.NullLevel("birth_year"),
            cll.CustomLevel(
                "birth_year_l = birth_year_r AND birth_month_l = birth_month_r"
                " AND birth_day_l = birth_day_r",
                "Exact",
            ),
            cll.CustomLevel(
                "birth_year_l = birth_year_r AND birth_month_l = birth_day_r"
                " AND birth_day_l = birth_month_r",
                "Day and month swapped",
            ),
            cll.CustomLevel(
                "birth_month_l = birth_month_r AND birth_day_l = birth_day_r",
                "Same day, another year",
            ),
            cll.CustomLevel("abs(birth_year_l - birth_year_r) <= 1", "Within a year"),
            cll.ElseLevel(),
        ],
        output_column_name="birth_date",
        comparison_description="Date of birth: exact, transposed, same day, near year",
    )
    return SettingsCreator(
        link_type="link_only",
        unique_id_column_name="source_id",
        blocking_rules_to_generate_predictions=[
            block_on("birth_year", "family_soundex"),
            block_on("postcode", "given_initial"),
            block_on("phone"),
        ],
        comparisons=[
            given_name,
            cl.JaroWinklerAtThresholds("family_name", [0.92, 0.80]),
            birth_date,
            cl.ExactMatch("sex"),
            cl.ExactMatch("postcode"),
            cl.ExactMatch("street"),
            cl.ExactMatch("phone"),
        ],
        retain_intermediate_calculation_columns=False,
    )


@dataclass(frozen=True, slots=True)
class Pair:
    """A scored candidate pair, always as Hospital A and Clinic B."""

    hospital_a_id: str
    clinic_b_id: str
    probability: float
    weight: float


def train_and_predict(records: Sequence[Record]) -> tuple[list[Pair], dict[str, Any]]:
    """Train the model on the records (no ground truth) and score candidate pairs at or above
    the review threshold. Returns the pairs and the trained model."""
    db_api = DuckDBAPI()
    frames = [
        db_api.register(
            [record.for_splink() for record in records if record.source == source],
            dataset_display_name=source,
        )
        for source in LINKED_SOURCES
    ]
    linker = Linker(frames, settings())
    linker.training.estimate_probability_two_random_records_match(
        [block_on("given_name", "family_name", "birth_year", "birth_month", "birth_day")],
        recall=0.8,
    )
    linker.training.estimate_u_using_random_sampling(max_pairs=1e6, seed=SEED)
    linker.training.estimate_parameters_using_expectation_maximisation(
        block_on("birth_year", "family_soundex")
    )
    linker.training.estimate_parameters_using_expectation_maximisation(
        block_on("postcode", "given_initial")
    )
    predictions = linker.inference.predict(threshold_match_probability=REVIEW_THRESHOLD)
    pairs = [pair_of(row) for row in predictions.as_record_list()]
    model: dict[str, Any] = linker.misc.save_model_to_json()
    return pairs, model


def pair_of(row: Mapping[str, Any]) -> Pair:
    """A prediction row as a Hospital A and Clinic B pair, whichever side each came from."""
    sides = {
        row["source_dataset_l"]: row["source_id_l"],
        row["source_dataset_r"]: row["source_id_r"],
    }
    return Pair(
        hospital_a_id=str(sides["hospital_a"]),
        clinic_b_id=str(sides["clinic_b"]),
        probability=float(row["match_probability"]),
        weight=float(row["match_weight"]),
    )


# Decisions ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Link:
    hospital_a_id: str
    clinic_b_id: str
    probability: float | None
    weight: float | None
    decided_by: str  # auto or steward


@dataclass(frozen=True, slots=True)
class Review:
    hospital_a_id: str
    clinic_b_id: str
    probability: float
    weight: float
    reason: str  # uncertain, dq06_sex_and_year, already_linked


def conflicting_demographics(a: Record, b: Record) -> bool:
    """DQ-06: different sex and birth years more than 2 apart."""
    different_sex = "U" not in (a.sex, b.sex) and a.sex != b.sex
    far_years = (
        a.birth_year is not None
        and b.birth_year is not None
        and abs(a.birth_year - b.birth_year) > 2
    )
    return different_sex and far_years


def decide(
    pairs: Iterable[Pair],
    records: Mapping[tuple[str, str], Record],
    decisions: Mapping[tuple[str, str], str],
    auto_threshold: float = AUTO_THRESHOLD,
) -> tuple[list[Link], list[Review]]:
    """Links and review entries: steward links first, then automatic links one to one, most
    probable first; everything else at or above the review threshold is queued."""
    links: list[Link] = []
    linked_a: set[str] = set()
    linked_b: set[str] = set()
    scored = {(p.hospital_a_id, p.clinic_b_id): p for p in pairs}

    for (a_id, b_id), decision in sorted(decisions.items()):
        if decision == "link" and a_id not in linked_a and b_id not in linked_b:
            pair = scored.get((a_id, b_id))
            links.append(
                Link(
                    a_id,
                    b_id,
                    pair.probability if pair else None,
                    pair.weight if pair else None,
                    "steward",
                )
            )
            linked_a.add(a_id)
            linked_b.add(b_id)

    reviews: list[Review] = []
    ordered = sorted(
        scored.values(), key=lambda p: (-p.probability, p.hospital_a_id, p.clinic_b_id)
    )
    for pair in ordered:
        key = (pair.hospital_a_id, pair.clinic_b_id)
        if key in decisions:
            continue  # decided by a steward: linked above, or rejected
        if pair.hospital_a_id in linked_a or pair.clinic_b_id in linked_b:
            reason = "already_linked"
        elif conflicting_demographics(
            records[("hospital_a", pair.hospital_a_id)], records[("clinic_b", pair.clinic_b_id)]
        ):
            reason = "dq06_sex_and_year"
        elif pair.probability >= auto_threshold:
            links.append(Link(*key, pair.probability, pair.weight, "auto"))
            linked_a.add(pair.hospital_a_id)
            linked_b.add(pair.clinic_b_id)
            continue
        else:
            reason = "uncertain"
        reviews.append(Review(*key, pair.probability, pair.weight, reason))
    return links, reviews


@dataclass(frozen=True, slots=True)
class PersonLink:
    source: str
    source_id: str
    golden_id: str
    probability: float | None
    weight: float | None
    decided_by: str  # anchor, auto or steward


def golden_id(source: str, source_id: str) -> str:
    return f"{source}/{source_id}"


def person_links(
    records: Iterable[Record], links: Iterable[Link], unmatched: Iterable[tuple[str, str]]
) -> list[PersonLink]:
    """Every record's golden person: Hospital A records and unlinked Clinic B records anchor
    their own, a linked Clinic B record joins its Hospital A record's, and the unmatched
    sources' patients anchor their own."""
    by_b = {link.clinic_b_id: link for link in links}
    result = []
    for record in records:
        link = by_b.get(record.source_id) if record.source == "clinic_b" else None
        if link:
            result.append(
                PersonLink(
                    record.source,
                    record.source_id,
                    golden_id("hospital_a", link.hospital_a_id),
                    link.probability,
                    link.weight,
                    link.decided_by,
                )
            )
        else:
            anchor = golden_id(record.source, record.source_id)
            result.append(PersonLink(record.source, record.source_id, anchor, None, None, "anchor"))
    for source, source_id in unmatched:
        result.append(
            PersonLink(source, source_id, golden_id(source, source_id), None, None, "anchor")
        )
    return result


# The run -----------------------------------------------------------------------------------


def read_decisions(conn: Conn) -> dict[tuple[str, str], str]:
    rows = conn.execute(
        "SELECT hospital_a_id, clinic_b_id, decision FROM mpi.steward_decision"
    ).fetchall()
    return {(row[0], row[1]): row[2] for row in rows}


def read_unmatched(conn: Conn) -> list[tuple[str, str]]:
    rows = conn.execute(
        "SELECT source, resource_id FROM raw_phi.fhir_patient WHERE source = ANY(%s)"
        " ORDER BY source, resource_id",
        (list(UNMATCHED_SOURCES),),
    ).fetchall()
    return [(row[0], row[1]) for row in rows]


def write_run(
    conn: Conn,
    run: str,
    counts: Mapping[str, Any],
    model: Mapping[str, Any],
    links: Sequence[PersonLink],
    reviews: Sequence[Review],
) -> None:
    """Replace the golden persons, links and review queue, and record the run."""
    conn.execute("TRUNCATE mpi.person_links, mpi.golden_person, mpi.match_review")
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO mpi.golden_person (golden_id, run_id) VALUES (%s, %s)",
            [(gid, run) for gid in sorted({link.golden_id for link in links})],
        )
        cur.executemany(
            "INSERT INTO mpi.person_links (source, source_id, golden_id, match_probability,"
            " match_weight, decided_by, run_id) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            [
                (
                    link.source,
                    link.source_id,
                    link.golden_id,
                    link.probability,
                    link.weight,
                    link.decided_by,
                    run,
                )
                for link in links
            ],
        )
        cur.executemany(
            "INSERT INTO mpi.match_review (run_id, hospital_a_id, clinic_b_id,"
            " match_probability, match_weight, reason) VALUES (%s, %s, %s, %s, %s, %s)",
            [
                (run, r.hospital_a_id, r.clinic_b_id, r.probability, r.weight, r.reason)
                for r in reviews
            ],
        )
    conn.execute(
        "INSERT INTO mpi.match_run (run_id, auto_threshold, review_threshold, counts, model)"
        " VALUES (%s, %s, %s, %s, %s)",
        (run, AUTO_THRESHOLD, REVIEW_THRESHOLD, Jsonb(dict(counts)), Jsonb(dict(model))),
    )


def run_match(conn: Conn, run: str) -> dict[str, Any]:
    """Match, decide and write, inside the caller's transaction. Returns the run's counts."""
    conn.execute("SET LOCAL ROLE engineer")
    records = read_records(conn)
    by_key = {(record.source, record.source_id): record for record in records}
    pairs, model = train_and_predict(records)
    links, reviews = decide(pairs, by_key, read_decisions(conn))
    unmatched = read_unmatched(conn)
    golden = person_links(records, links, unmatched)
    counts: dict[str, Any] = {
        "records": dict(sorted(Counter(r.source for r in records).items())),
        "unmatched_records": dict(sorted(Counter(s for s, _ in unmatched).items())),
        "candidate_pairs": len(pairs),
        "links": dict(sorted(Counter(link.decided_by for link in links).items())),
        "review": dict(sorted(Counter(review.reason for review in reviews).items())),
        "golden_persons": len({link.golden_id for link in golden}),
    }
    write_run(conn, run, counts, model, golden, reviews)
    conn.execute("RESET ROLE")
    return counts


def main() -> int:
    started = time.monotonic()
    run = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    with psycopg.connect(warehouse_dsn()) as conn:
        counts = run_match(conn, run)
    print(
        json.dumps(
            {"run": run, **counts, "seconds": round(time.monotonic() - started, 1)}, indent=2
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
