"""FR-DE5 and DQ-08: the leak scan finds PHI patterns and patients' identifiers in published
text, and scores the planted PHI against the truth."""

from collections.abc import Iterator

import psycopg
import pytest
from psycopg.rows import TupleRow

from deid.keys import Keys, load_key
from deid.scan import (
    EXCLUDED_TABLES,
    Planted,
    identifiers,
    scan,
    scan_value,
    score_planted,
    text_columns,
    tokens,
)
from hdp_env import warehouse_dsn

IDS = identifiers(
    [("Maria218 Sofia44", "Bahringer146"), ("Linda", "Chen"), (None, "Ito"), ("Al", "X")],
    ["6f2f5a3e-4b1c-4d2e-9f00-1234567890ab", "CB000123", "12345"],
)


def test_tokens_keep_hyphens_and_apostrophes_inside_words() -> None:
    assert tokens("O'Neil saw Maria218 (MRN CB000123); 6f2f-4b1c.") == [
        "o'neil",
        "saw",
        "maria218",
        "mrn",
        "cb000123",
        "6f2f-4b1c",
    ]


def test_only_distinctive_identifiers_are_kept() -> None:
    assert IDS.name_tokens == {"maria218", "sofia44", "bahringer146"}
    assert IDS.full_names == {("maria", "bahringer"), ("linda", "chen")}  # not "al x"
    assert IDS.record_numbers == {"6f2f5a3e-4b1c-4d2e-9f00-1234567890ab", "cb000123"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Seen with Maria218 today", {"KNOWN_NAME"}),
        ("Spoke to linda chen at length", {"KNOWN_FULL_NAME"}),
        ("chart CB000123", {"KNOWN_MRN", "MRN"}),
        ("id 6F2F5A3E-4B1C-4D2E-9F00-1234567890AB on file", {"KNOWN_MRN"}),
        ("Call 617-555-0123", {"PHONE_NUMBER"}),
        ("Seen on 03/14/2021", {"DATE_TIME"}),
        ("<PERSON> seen on <DATE_TIME> at <PHONE_NUMBER>", set()),
        ("Linda reviewed; Chen agreed", set()),  # not side by side
        ("Hemoglobin A1c/Hemoglobin.total in Blood", set()),
    ],
)
def test_scan_value(text: str, expected: set[str]) -> None:
    assert scan_value(text, IDS) == expected


def test_planted_values_are_scored_against_their_notes() -> None:
    planted = [
        Planted("d1", "name", "Linda Chen"),
        Planted("d1", "phone", "617-555-0123"),
        Planted("d2", "mrn", "HA-0012345"),
        Planted("d3", "date", "03/14/2021"),
        Planted("d4", "name", "Omar Haddad"),
    ]
    notes = {
        "d1": ("<PERSON> at 617-555-0123", "scrubbed"),
        "d2": ("chart <MRN>", "scrubbed"),
        "d3": (None, "dropped"),
    }
    score = score_planted(planted, notes)
    assert (score.values, score.found, score.in_dropped_notes, score.missing_notes) == (
        5,
        1,
        1,
        1,
    )
    assert score.by_kind["phone"] == {"values": 1, "found": 1}
    assert score.by_kind["name"] == {"values": 2, "found": 0}


def test_case_is_ignored_when_scoring() -> None:
    score = score_planted([Planted("d1", "name", "Linda Chen")], {"d1": ("LINDA CHEN", "scrubbed")})
    assert score.found == 1


def test_the_re_identification_map_is_never_scanned() -> None:
    assert ("deid", "person_map") in EXCLUDED_TABLES


# Integration: a real scan (needs make deid-build and make deid-notes), rolled back. ---------


@pytest.fixture
def conn() -> Iterator[psycopg.Connection[TupleRow]]:
    with (
        psycopg.connect(warehouse_dsn()) as connection,
        connection.transaction(force_rollback=True),
    ):
        yield connection


@pytest.mark.integration
def test_every_text_column_of_the_published_zones_is_scanned(
    conn: psycopg.Connection[TupleRow],
) -> None:
    columns = text_columns(conn)
    assert ("deid", "document_reference", "note_text") in columns
    assert ("deid", "observation", "value_text") in columns
    assert any(schema == "cdm" for schema, _, _ in columns)
    assert not any((s, t) == ("deid", "person_map") for s, t, _ in columns)
    assert not any(s in ("raw_phi", "mpi", "truth") for s, _, _ in columns)


@pytest.mark.integration
def test_a_scan_is_recorded_with_its_findings(conn: psycopg.Connection[TupleRow]) -> None:
    result = scan(conn, Keys(load_key()), "test-scan")
    row = conn.execute(
        "SELECT columns_scanned, findings, planted_values, planted_found, dq08_passed"
        " FROM ops.phi_scan WHERE run_id = 'test-scan'"
    ).fetchone()
    assert row is not None
    findings = sum(f["values"] for f in result["findings"])
    planted = result["planted"]
    assert row[:4] == (result["columns_scanned"], findings, planted["values"], planted["found"])
    assert row[4] is result["dq08_passed"]
    assert planted["values"] > 0
    assert planted["missing_notes"] == 0
