"""FR-DE1 to FR-DE3 and DQ-09: the de-identified zone is built from raw_phi and the patient index
with pseudonyms, shifted dates and no direct identifiers."""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import psycopg
import pytest
from psycopg.rows import TupleRow

from deid.build import SPECS, Anchor, balanced, person_row, rebuild
from deid.keys import Keys
from hdp_env import warehouse_dsn

KEY = bytes(range(32))
TODAY = date(2026, 12, 8)


def _anchor(**fields: object) -> Anchor:
    values: dict[str, object] = {
        "gender": "female",
        "birth_date": date(1970, 3, 4),
        "deceased": False,
        "deceased_at": None,
        "state": "Massachusetts",
        "postcode": "02118-1234",
        "race_code": "2106-3",
        "ethnicity_code": "2186-5",
    }
    values.update(fields)
    return Anchor(**values)  # type: ignore[arg-type]


def test_a_person_is_shifted_and_generalised() -> None:
    row = person_row("k", -30, ["hospital_a", "clinic_b"], _anchor(), TODAY)
    assert row.birth_date == date(1970, 2, 2)
    assert (row.state, row.zip3, row.gender) == ("MA", "021", "female")
    assert row.sources == ["clinic_b", "hospital_a"]
    assert not row.aged_90_plus
    assert (row.race_code, row.ethnicity_code) == ("2106-3", "2186-5")


def test_a_death_moves_by_exactly_the_shift() -> None:
    died = datetime(2020, 3, 8, 6, 30, tzinfo=UTC)  # a daylight-saving weekend in the US
    row = person_row("k", 200, [], _anchor(deceased_at=died), TODAY)
    assert row.deceased
    assert row.deceased_at is not None
    assert row.deceased_at - died == timedelta(days=200)


def test_over_89_the_birth_date_is_withheld() -> None:
    row = person_row("k", 10, [], _anchor(birth_date=date(1930, 1, 1)), TODAY)
    assert row.aged_90_plus
    assert row.birth_date is None


def test_a_clinic_b_anchor_maps_its_codes() -> None:
    anchor = Anchor("F", date(1980, 1, 1), False, None, "MA", "03601")
    row = person_row("k", 1, ["clinic_b"], anchor, TODAY)
    assert (row.gender, row.state, row.zip3) == ("female", "MA", "000")


def test_specs_cover_every_clinical_table_once_with_shifted_dates() -> None:
    names = [spec.name for spec in SPECS]
    assert names == [
        "encounter",
        "condition",
        "observation",
        "medication_request",
        "procedure",
        "immunization",
    ]
    assert all(spec.dates for spec in SPECS)
    assert all(
        ref.column != "patient_id" and not ref.column.endswith("name")
        for spec in SPECS
        for ref in spec.refs
    )


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ({"raw_rows": 10, "deid_rows": 9, "no_person_rows": 1, "shift_errors": 0}, True),
        ({"raw_rows": 10, "deid_rows": 9, "no_person_rows": 0, "shift_errors": 0}, False),
        ({"raw_rows": 10, "deid_rows": 10, "no_person_rows": 0, "shift_errors": 1}, False),
    ],
)
def test_balanced(result: dict[str, int], expected: bool) -> None:
    assert balanced(result) is expected


# Integration: a real build (needs make mpi-match), rolled back. About a minute. -----------------


@pytest.fixture(scope="module")
def built() -> Iterator[tuple[psycopg.Connection[TupleRow], dict[str, object]]]:
    with (
        psycopg.connect(warehouse_dsn()) as connection,
        connection.transaction(force_rollback=True),
    ):
        result = rebuild(connection, Keys(KEY), TODAY)
        yield connection, result


@pytest.mark.integration
def test_every_table_balances_with_dates_moved_by_exactly_the_shift(
    built: tuple[psycopg.Connection[TupleRow], dict[str, object]],
) -> None:
    _, result = built
    assert result["balanced"] is True
    tables = result["tables"]
    assert isinstance(tables, dict)
    assert all(t["shift_errors"] == 0 for t in tables.values())
    assert all(t["deid_rows"] > 0 for t in tables.values())


@pytest.mark.integration
def test_every_golden_person_has_one_pseudonym_and_one_person_row(
    built: tuple[psycopg.Connection[TupleRow], dict[str, object]],
) -> None:
    conn, result = built
    row = conn.execute(
        "SELECT (SELECT count(*) FROM mpi.golden_person), (SELECT count(*) FROM deid.person_map),"
        " (SELECT count(*) FROM deid.person),"
        " (SELECT count(*) FROM deid.person p JOIN deid.person_map m USING (person_key))"
    ).fetchone()
    assert row is not None
    assert len(set(row)) == 1
    assert row[0] == result["persons"]


@pytest.mark.integration
def test_birth_dates_move_by_the_person_shift(
    built: tuple[psycopg.Connection[TupleRow], dict[str, object]],
) -> None:
    conn, _ = built
    wrong = conn.execute(
        "SELECT count(*) FROM deid.person p JOIN deid.person_map m USING (person_key)"
        " JOIN mpi.person_links l ON l.golden_id = m.golden_id AND l.decided_by = 'anchor'"
        " JOIN raw_phi.fhir_patient r ON r.source = l.source AND r.resource_id = l.source_id"
        " WHERE p.birth_date IS NOT NULL AND p.birth_date - r.birth_date <> m.date_shift_days"
    ).fetchone()
    assert wrong == (0,)


@pytest.mark.integration
def test_no_direct_identifier_columns_reach_deid(
    built: tuple[psycopg.Connection[TupleRow], dict[str, object]],
) -> None:
    conn, _ = built
    rows = conn.execute(
        "SELECT table_name, column_name FROM information_schema.columns"
        " WHERE table_schema = 'deid' AND table_name <> 'person_map'"
        " AND column_name ~ '(^|_)(names?|mrn|phone|address|street|city|postal|zip|golden)(_|$)"
        "|^resource(_id)?$|^patient_id$'"
    ).fetchall()
    assert rows == []


@pytest.mark.integration
@pytest.mark.parametrize(
    ("role", "table", "allowed"),
    [
        # GOV-3: the analyst reads the person through the masking view only (ADR-015).
        ("analyst", "deid.person", False),
        ("analyst", "deid.person_masked", True),
        ("analyst", "deid.document_reference", False),
        ("analyst", "deid.document_reference_masked", True),
        ("analyst", "deid.observation", True),
        ("analyst", "deid.person_map", False),
        ("steward", "deid.person_map", True),
        ("researcher", "deid.person", False),
        ("analyst", "ops.deid_accounting", False),
    ],
)
def test_deid_access(
    built: tuple[psycopg.Connection[TupleRow], dict[str, object]],
    role: str,
    table: str,
    allowed: bool,
) -> None:
    conn, _ = built
    row = conn.execute("SELECT has_table_privilege(%s, %s, 'SELECT')", (role, table)).fetchone()
    assert row == (allowed,)
