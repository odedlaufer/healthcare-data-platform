"""FR-DE4: Presidio and the deterministic detectors scrub PHI from note text. These load the
spaCy model once (a few seconds)."""

from collections.abc import Iterator

import pytest

from deid.patterns import PatientIdentifiers
from deid.scrub import Scrubber, residual

PATIENT = PatientIdentifiers(
    given_names="Maria218", family_name="Bahringer146", mrn="a1b2c3d4", city="Boston"
)
NOTE = (
    "2021-03-14\n\n# History of Present Illness\nMaria218\n is a 45 year-old female.\n"
    "Patient's daughter Linda Chen can be reached at (617) 555-0142.\n"
    "Records received from outside facility under MRN HA-0012345.\n"
    "Previously seen on March 14, 2019 for the same complaint.\n"
    "Referred by Dr. Omar Haddad (MRN 00045678).\n"
    "# Medications\nHydrochlorothiazide 25 MG Oral Tablet\n"
)
PHI = (
    "Maria218",
    "Linda Chen",
    "Linda",
    "(617) 555-0142",
    "HA-0012345",
    "March 14, 2019",
    "2021-03-14",
    "Omar Haddad",
    "00045678",
)


@pytest.fixture(scope="module")
def scrubber() -> Iterator[Scrubber]:
    yield Scrubber()


def test_a_note_is_scrubbed_of_every_identifier(scrubber: Scrubber) -> None:
    result = scrubber.scrub(NOTE, PATIENT)
    assert result.status == "scrubbed"
    assert result.text is not None
    for value in PHI:
        assert value not in result.text, value
    assert "Hydrochlorothiazide 25 MG Oral Tablet" in result.text  # clinical content kept
    assert "<PERSON>" in result.text
    assert "<PHONE_NUMBER>" in result.text
    assert result.entities["PERSON"] >= 3
    assert residual(result.text, PATIENT) == []


def test_ages_over_89_become_90_plus(scrubber: Scrubber) -> None:
    result = scrubber.scrub("The patient is a 93 year-old male.", PatientIdentifiers())
    assert result.text is not None
    assert "93" not in result.text


@pytest.mark.parametrize("text", [None, "", "  \n "])
def test_an_empty_note_is_empty(scrubber: Scrubber, text: str | None) -> None:
    result = scrubber.scrub(text, PATIENT)
    assert (result.text, result.status) == (None, "empty")


def test_residual_finds_what_scrubbing_would_have_to_drop() -> None:
    assert residual("seen by Maria218 on 03/14/2021", PATIENT)
    assert residual("<PERSON> seen on <DATE_TIME>", PATIENT) == []
