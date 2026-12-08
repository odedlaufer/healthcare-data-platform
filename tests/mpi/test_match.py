"""FR-MPI2 to FR-MPI5: candidate pairs are decided one to one, stewards' decisions win, and
every record ends up in exactly one golden person."""

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn
from mpi.match import (
    Link,
    Pair,
    Record,
    conflicting_demographics,
    decide,
    golden_id,
    pair_of,
    person_links,
    run_match,
    settings,
    soundex,
)


def _record(source: str, source_id: str, **fields: Any) -> Record:
    values: dict[str, Any] = {
        "given_name": "ann",
        "given_aliases": ["ann"],
        "family_name": "smith",
        "birth_year": 1970,
        "birth_month": 3,
        "birth_day": 4,
        "sex": "F",
        "street": "1 main st",
        "postcode": "02118",
        "phone": "5551112222",
    }
    values.update(fields)
    return Record(source=source, source_id=source_id, **values)


RECORDS = {
    ("hospital_a", "a1"): _record("hospital_a", "a1"),
    ("hospital_a", "a2"): _record("hospital_a", "a2", given_name="bob", sex="M"),
    ("clinic_b", "b1"): _record("clinic_b", "b1"),
    ("clinic_b", "b2"): _record("clinic_b", "b2"),
    ("clinic_b", "b3"): _record("clinic_b", "b3", sex="M", birth_year=1990),
}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("robert", "R163"),
        ("rupert", "R163"),
        ("ashcraft", "A261"),
        ("tymczak", "T522"),
        ("pfister", "P236"),
        ("lee", "L000"),
        ("o neil", "O540"),
        ("", None),
        (None, None),
    ],
)
def test_soundex(value: str | None, expected: str | None) -> None:
    assert soundex(value) == expected


def test_a_record_for_splink_derives_its_blocking_fields() -> None:
    row = _record("clinic_b", "b1", family_name="robert").for_splink()
    assert (row["family_soundex"], row["given_initial"]) == ("R163", "a")
    assert _record("clinic_b", "b9", given_name=None).for_splink()["given_initial"] is None


def test_pair_of_reads_either_side() -> None:
    row = {
        "source_dataset_l": "clinic_b",
        "source_id_l": "b1",
        "source_dataset_r": "hospital_a",
        "source_id_r": "a1",
        "match_probability": 0.995,
        "match_weight": 7.6,
    }
    assert pair_of(row) == Pair("a1", "b1", 0.995, 7.6)


def test_dq06_needs_both_different_sex_and_distant_years() -> None:
    a = RECORDS[("hospital_a", "a1")]
    assert conflicting_demographics(a, RECORDS[("clinic_b", "b3")])  # M vs F, 20 years
    assert not conflicting_demographics(a, _record("clinic_b", "x", sex="M"))  # same year
    assert not conflicting_demographics(a, _record("clinic_b", "x", birth_year=1990))  # same sex
    assert not conflicting_demographics(a, _record("clinic_b", "x", sex="U", birth_year=1990))


def test_auto_links_are_one_to_one_and_most_probable_first() -> None:
    pairs = [Pair("a1", "b1", 0.995, 8.0), Pair("a1", "b2", 0.999, 9.0)]
    links, reviews = decide(pairs, RECORDS, {})
    assert links == [Link("a1", "b2", 0.999, 9.0, "auto")]
    assert [(r.clinic_b_id, r.reason) for r in reviews] == [("b1", "already_linked")]


def test_uncertain_pairs_are_queued_not_linked() -> None:
    links, reviews = decide([Pair("a1", "b1", 0.9, 3.2)], RECORDS, {})
    assert links == []
    assert [(r.hospital_a_id, r.clinic_b_id, r.reason) for r in reviews] == [
        ("a1", "b1", "uncertain")
    ]


def test_a_confident_pair_with_conflicting_demographics_is_queued() -> None:
    links, reviews = decide([Pair("a1", "b3", 0.999, 9.9)], RECORDS, {})
    assert links == []
    assert [r.reason for r in reviews] == ["dq06_sex_and_year"]


def test_steward_decisions_win() -> None:
    pairs = [Pair("a1", "b1", 0.999, 9.0), Pair("a2", "b2", 0.85, 2.0)]
    decisions = {("a1", "b1"): "reject", ("a2", "b2"): "link", ("a1", "b3"): "link"}
    links, reviews = decide(pairs, RECORDS, decisions)
    assert sorted(links, key=lambda link: link.clinic_b_id) == [
        Link("a2", "b2", 0.85, 2.0, "steward"),
        Link("a1", "b3", None, None, "steward"),  # linked even though the model missed it
    ]
    assert reviews == []  # the rejected pair is not queued again


def test_golden_persons_cover_every_record_once() -> None:
    records = list(RECORDS.values())
    links = [Link("a1", "b1", 0.999, 9.0, "auto")]
    golden = person_links(records, links, [("mimic", "m1")])
    by_record = {(g.source, g.source_id): g for g in golden}
    assert len(golden) == len(by_record) == len(records) + 1
    assert by_record[("clinic_b", "b1")].golden_id == by_record[("hospital_a", "a1")].golden_id
    assert by_record[("clinic_b", "b1")].decided_by == "auto"
    assert by_record[("clinic_b", "b2")].golden_id == golden_id("clinic_b", "b2")
    assert by_record[("mimic", "m1")].golden_id == "mimic/m1"
    assert {g.golden_id for g in golden} == {
        "hospital_a/a1",
        "hospital_a/a2",
        "clinic_b/b2",
        "clinic_b/b3",
        "mimic/m1",
    }


def test_settings_build_a_link_only_model() -> None:
    created = settings().create_settings_dict(sql_dialect_str="duckdb")
    assert created["link_type"] == "link_only"
    assert created["unique_id_column_name"] == "source_id"
    assert [c["output_column_name"] for c in created["comparisons"]] == [
        "given_name",
        "family_name",
        "birth_date",
        "sex",
        "postcode",
        "street",
        "phone",
    ]
    assert len(created["blocking_rules_to_generate_predictions"]) == 3


# Integration: a real match on the standardised records (needs: make mpi-standardise) ---------


@pytest.fixture
def conn() -> Iterator[psycopg.Connection[TupleRow]]:
    with (
        psycopg.connect(warehouse_dsn()) as connection,
        connection.transaction(force_rollback=True),
    ):
        yield connection


@pytest.mark.integration
def test_run_match_links_every_record_to_one_golden_person(
    conn: psycopg.Connection[TupleRow],
) -> None:
    counts = run_match(conn, "test-run")
    totals = conn.execute(
        "SELECT (SELECT count(*) FROM mpi.person_record),"
        " (SELECT count(*) FROM raw_phi.fhir_patient WHERE source = 'mimic'),"
        " (SELECT count(*) FROM mpi.person_links),"
        " (SELECT count(*) FROM mpi.golden_person),"
        " (SELECT count(*) FROM mpi.match_run WHERE run_id = 'test-run')"
    ).fetchone()
    assert totals is not None
    records, mimic, links, golden, runs = totals
    assert links == records + mimic
    assert golden == counts["golden_persons"]
    assert runs == 1
    no_two_b_per_a = conn.execute(
        "SELECT count(*) FROM (SELECT golden_id FROM mpi.person_links WHERE source = 'clinic_b'"
        " GROUP BY golden_id HAVING count(*) > 1) many"
    ).fetchone()
    assert no_two_b_per_a == (0,)


@pytest.mark.integration
@pytest.mark.parametrize(("role", "allowed"), [("steward", True), ("analyst", False)])
def test_matching_tables_are_steward_only(
    conn: psycopg.Connection[TupleRow], role: str, allowed: bool
) -> None:
    for table in (
        "mpi.golden_person",
        "mpi.person_links",
        "mpi.match_review",
        "mpi.steward_decision",
        "mpi.match_run",
    ):
        row = conn.execute("SELECT has_table_privilege(%s, %s, 'SELECT')", (role, table)).fetchone()
        assert row == (allowed,), table


@pytest.mark.integration
def test_a_steward_can_record_a_decision(conn: psycopg.Connection[TupleRow]) -> None:
    conn.execute("SET LOCAL ROLE steward")
    conn.execute(
        "INSERT INTO mpi.steward_decision (hospital_a_id, clinic_b_id, decision)"
        " VALUES ('a-test', 'b-test', 'reject')"
    )
    row = conn.execute(
        "SELECT decision FROM mpi.steward_decision WHERE hospital_a_id = 'a-test'"
    ).fetchone()
    assert row == ("reject",)
