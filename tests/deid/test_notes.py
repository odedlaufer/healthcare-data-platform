"""FR-DE4: notes are copied into deid with keys and shifted dates, and scrubbed. Integration:
needs make deid-build; scrubs a few notes serially with a real Presidio engine, rolled back."""

from collections.abc import Iterator, Sequence

import psycopg
import pytest
from psycopg.rows import TupleRow

from deid.keys import Keys
from deid.notes import NOTE_SPEC, build_notes, default_workers
from deid.patterns import PatientIdentifiers, detect
from deid.scrub import Scrubber, ScrubResult
from hdp_env import warehouse_dsn

KEY = bytes(range(32))
LIMIT = 25


def test_the_note_spec_shifts_the_document_date() -> None:
    assert NOTE_SPEC.name == "document_reference"
    assert NOTE_SPEC.dates == ("document_at",)
    assert "note_text" not in NOTE_SPEC.columns  # scrubbed, never copied


def test_default_workers_leaves_room_for_the_database() -> None:
    assert default_workers() >= 1


@pytest.fixture(scope="module")
def built() -> Iterator[tuple[psycopg.Connection[TupleRow], dict[str, object]]]:
    scrubber = Scrubber()

    def scrub_map(items: Sequence[tuple[str | None, PatientIdentifiers]]) -> list[ScrubResult]:
        return [scrubber.scrub(text, patient) for text, patient in items]

    with (
        psycopg.connect(warehouse_dsn()) as connection,
        connection.transaction(force_rollback=True),
    ):
        yield connection, build_notes(connection, Keys(KEY), scrub_map, LIMIT)


@pytest.mark.integration
def test_a_limited_run_writes_that_many_notes_with_no_shift_errors(
    built: tuple[psycopg.Connection[TupleRow], dict[str, object]],
) -> None:
    _, result = built
    table = result["table"]
    assert isinstance(table, dict)
    assert table["deid_rows"] == LIMIT
    assert table["shift_errors"] == 0
    assert result["balanced"] is False  # only part of the notes: never published
    notes = result["notes"]
    assert isinstance(notes, dict)
    assert sum(notes.values()) == LIMIT


@pytest.mark.integration
def test_scrubbed_notes_hold_none_of_their_patients_identifiers(
    built: tuple[psycopg.Connection[TupleRow], dict[str, object]],
) -> None:
    conn, _ = built
    rows = conn.execute(
        "SELECT d.note_text, p.given_names, p.family_name, p.mrn, p.phone, p.address_line, p.city"
        " FROM deid.document_reference d JOIN deid.person_map m USING (person_key)"
        " JOIN mpi.person_links l ON l.golden_id = m.golden_id AND l.source = 'hospital_a'"
        " JOIN raw_phi.fhir_patient p ON p.source = l.source AND p.resource_id = l.source_id"
        " WHERE d.scrub_status = 'scrubbed'"
    ).fetchall()
    assert rows
    for text, *identifiers in rows:
        assert detect(text, PatientIdentifiers(*identifiers)) == []
