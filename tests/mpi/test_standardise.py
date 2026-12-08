"""FR-MPI1: both sources' person records are standardised into one comparable shape."""

from collections.abc import Iterator
from datetime import date
from typing import Any, ClassVar

import psycopg
import pytest
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn
from mpi.standardise import (
    aliases,
    city,
    default_namer,
    first_given,
    name,
    phone,
    plain,
    postcode,
    rebuild,
    sex,
    standardise,
    state,
    street,
)


class FakeNamer:
    """A tiny nickname list: canonicals_of gives a nickname's formal names."""

    FORMAL: ClassVar[dict[str, set[str]]] = {
        "jim": {"james"},
        "chris": {"christopher", "christina"},
        "liz": {"elizabeth"},
    }

    def canonicals_of(self, name: str) -> set[str]:
        return self.FORMAL.get(name, set())


NAMER = FakeNamer()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("José", "jose"),
        ("O'Brien", "obrien"),
        ("D\N{RIGHT SINGLE QUOTATION MARK}Angelo", "dangelo"),
        ("SMITH-JONES", "smith jones"),
        ("  Mary   Ann ", "mary ann"),
        ("", None),
        (None, None),
        ("123", None),
    ],
)
def test_name(value: str | None, expected: str | None) -> None:
    assert name(value) == expected


def test_plain_keeps_digits_and_spaces() -> None:
    assert plain("Ñandú 12") == "nandu 12"


@pytest.mark.parametrize(
    ("value", "expected"), [("Ann Marie", "ann"), ("ANN", "ann"), ("", None), (None, None)]
)
def test_first_given(value: str | None, expected: str | None) -> None:
    assert first_given(value) == expected


def test_aliases_add_the_formal_forms() -> None:
    assert aliases("jim", NAMER) == ["james", "jim"]
    assert aliases("chris", NAMER) == ["chris", "christina", "christopher"]
    assert aliases("james", NAMER) == ["james"]
    assert aliases(None, NAMER) == []


def test_a_nickname_and_its_formal_name_share_an_alias() -> None:
    assert set(aliases("jim", NAMER)) & set(aliases("james", NAMER)) == {"james"}


def test_the_independent_nickname_list_links_common_nicknames() -> None:
    """The real list (carltonnorthern/nicknames), not the generator's noise table."""
    namer = default_namer()
    for nickname, formal in [("bill", "william"), ("bob", "robert"), ("jim", "james")]:
        assert formal in aliases(nickname, namer), nickname


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("123 Main Street", "123 main st"),
        ("123 MAIN ST", "123 main st"),
        ("45 North Elm Avenue Apartment 3", "45 n elm ave apt 3"),
        ("1 Main St., Suite #2", "1 main st"),  # first line only: Hospital A joins lines
        ("1 Main St, Apt 2", "1 main st"),
        ("", None),
        (None, None),
    ],
)
def test_street(value: str | None, expected: str | None) -> None:
    assert street(value) == expected


def test_city() -> None:
    assert city("SOUTH BOSTON") == city("South Boston") == "south boston"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Massachusetts", "MA"),
        ("MASSACHUSETTS", "MA"),
        ("ma", "MA"),
        ("New  York", "NY"),
        ("District of Columbia", "DC"),
        ("Atlantis", None),
        ("XX", None),
        (None, None),
    ],
)
def test_state(value: str | None, expected: str | None) -> None:
    assert state(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [("02118", "02118"), ("02118-1234", "02118"), ("2118", None), ("", None), (None, None)],
)
def test_postcode(value: str | None, expected: str | None) -> None:
    assert postcode(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("555-111-2222", "5551112222"),
        ("(555) 111-2222", "5551112222"),
        ("+1 555 111 2222", "5551112222"),
        ("5551112222", "5551112222"),
        ("555-1122", None),
        ("", None),
        (None, None),
    ],
)
def test_phone(value: str | None, expected: str | None) -> None:
    assert phone(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("male", "M"),
        ("female", "F"),
        ("M", "M"),
        ("F", "F"),
        ("U", "U"),
        ("other", "U"),
        (None, "U"),
    ],
)
def test_sex(value: str | None, expected: str) -> None:
    assert sex(value) == expected


HOSPITAL_A_ROW: dict[str, Any] = {
    "source_id": "p-1",
    "given": "James Robert",
    "family": "O'Neil",
    "birth_date": date(1970, 3, 4),
    "sex": "male",
    "street": "12 Elm Street, Apt 4",
    "city": "Boston",
    "state": "Massachusetts",
    "postcode": "02118",
    "phone": "555-111-2222",
}
CLINIC_B_ROW: dict[str, Any] = {
    "source_id": "CB-0001",
    "given": "JIM",
    "family": "ONEIL",
    "birth_date": date(1970, 4, 3),  # transposed: left to the matcher
    "sex": "M",
    "street": "12 ELM ST",
    "city": "BOSTON",
    "state": "MASSACHUSETTS",
    "postcode": "02118",
    "phone": "",
}


def test_the_same_person_from_both_sources_lines_up() -> None:
    a = standardise("hospital_a", HOSPITAL_A_ROW, NAMER)
    b = standardise("clinic_b", CLINIC_B_ROW, NAMER)
    assert (a.given_name, b.given_name) == ("james", "jim")
    assert set(a.given_aliases) & set(b.given_aliases) == {"james"}
    assert a.family_name == b.family_name == "oneil"
    for field in ("sex", "street", "city", "state", "postcode", "birth_year"):
        assert getattr(a, field) == getattr(b, field), field
    assert (a.street, a.state, a.phone, b.phone) == ("12 elm st", "MA", "5551112222", None)
    assert (a.birth_date, b.birth_date) == (date(1970, 3, 4), date(1970, 4, 3))


def test_a_record_without_a_birth_date_has_no_birth_year() -> None:
    record = standardise("hospital_a", {**HOSPITAL_A_ROW, "birth_date": None}, NAMER)
    assert (record.birth_date, record.birth_year) == (None, None)


# Integration: from the loaded raw_phi tables (needs: make up, fhir-flatten, clinic-b-load) ------


@pytest.fixture
def conn() -> Iterator[psycopg.Connection[TupleRow]]:
    with (
        psycopg.connect(warehouse_dsn()) as connection,
        connection.transaction(force_rollback=True),
    ):
        yield connection


@pytest.mark.integration
def test_rebuild_standardises_every_record_of_both_sources(
    conn: psycopg.Connection[TupleRow],
) -> None:
    expected = conn.execute(
        "SELECT (SELECT count(*) FROM raw_phi.fhir_patient WHERE source = 'hospital_a'),"
        " (SELECT count(*) FROM raw_phi.clinic_b_patient)"
    ).fetchone()
    assert expected is not None
    counts = rebuild(conn, NAMER)
    assert counts == {
        name: count
        for name, count in (("clinic_b", expected[1]), ("hospital_a", expected[0]))
        if count
    }
    stored = conn.execute(
        "SELECT source, count(*) FROM mpi.person_record GROUP BY source ORDER BY source"
    ).fetchall()
    assert dict(stored) == counts


@pytest.mark.integration
@pytest.mark.parametrize(("role", "allowed"), [("steward", True), ("analyst", False)])
def test_person_records_are_steward_only(
    conn: psycopg.Connection[TupleRow], role: str, allowed: bool
) -> None:
    row = conn.execute(
        "SELECT has_table_privilege(%s, 'mpi.person_record', 'SELECT')", (role,)
    ).fetchone()
    assert row == (allowed,)
