"""FR-SRC4: planted PHI is realistic, exactly located, and leaves the note otherwise intact."""

import random
import re
from collections import Counter
from datetime import date, datetime

import pytest

from sources.phi.plant import TEMPLATES, PhiKind, plant_phi, strip_planted

AS_OF = date(2026, 11, 1)
NOTE = (
    "\n2015-12-04\n\n# Chief Complaint\nNo complaints.\n\n# History of Present Illness\n"
    "Candice is a 2 year-old female.\n\n# Allergies\nNo Known Allergies.\n"
)
PHONE = re.compile(r"^(\(\d{3}\) |\d{3}[-.])555[-.]01\d{2}$")
MRN = re.compile(r"^(\d{8}|HA-\d{7}|MR\d{6})$")
DATE_FORMATS = ("%m/%d/%Y", "%B %d, %Y", "%Y-%m-%d", "%d %b %Y")


def _parse_date(value: str) -> date:
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    raise AssertionError(f"not a planted date format: {value}")


@pytest.mark.parametrize("seed", range(300))
def test_offsets_point_exactly_at_each_value(seed: int) -> None:
    text, planted = plant_phi(NOTE, random.Random(seed), AS_OF)
    assert planted
    for phi in planted:
        assert text[phi.start : phi.end] == phi.value


@pytest.mark.parametrize("seed", range(300))
def test_values_have_realistic_formats(seed: int) -> None:
    _, planted = plant_phi(NOTE, random.Random(seed), AS_OF, sentences=3)
    for phi in planted:
        if phi.kind is PhiKind.PHONE:
            assert PHONE.match(phi.value), phi.value
        elif phi.kind is PhiKind.MRN:
            assert MRN.match(phi.value), phi.value
        elif phi.kind is PhiKind.DATE:
            assert AS_OF.replace(year=AS_OF.year - 11) <= _parse_date(phi.value) <= AS_OF
        else:
            given, family = phi.value.split(" ")
            assert given.istitle() and family.istitle()


@pytest.mark.parametrize("seed", range(100))
def test_original_note_is_intact_around_the_planted_lines(seed: int) -> None:
    text, planted = plant_phi(NOTE, random.Random(seed), AS_OF, sentences=3)
    planted_lines = {text[: phi.start].count("\n") for phi in planted}
    kept = [line for n, line in enumerate(text.split("\n")) if n not in planted_lines]
    assert kept == NOTE.split("\n")
    assert len(planted_lines) <= 3


def test_every_kind_and_template_gets_used() -> None:
    kinds: Counter[PhiKind] = Counter()
    sentences: set[str] = set()
    for seed in range(200):
        text, planted = plant_phi(NOTE, random.Random(seed), AS_OF)
        kinds.update(phi.kind for phi in planted)
        sentences.update(text.split("\n"))
    assert set(kinds) == set(PhiKind)
    for template in TEMPLATES:
        prefix = template.split("{")[0]
        assert any(line.startswith(prefix) for line in sentences), template


def test_same_seed_same_result() -> None:
    assert plant_phi(NOTE, random.Random(5), AS_OF) == plant_phi(NOTE, random.Random(5), AS_OF)
    assert plant_phi(NOTE, random.Random(5), AS_OF) != plant_phi(NOTE, random.Random(6), AS_OF)


def test_works_on_a_note_without_line_breaks() -> None:
    text, planted = plant_phi("No complaints.", random.Random(1), AS_OF, sentences=1)
    assert text.endswith("No complaints.")
    assert all(text[phi.start : phi.end] == phi.value for phi in planted)


def test_zero_sentences_changes_nothing() -> None:
    assert plant_phi(NOTE, random.Random(1), AS_OF, sentences=0) == (NOTE, ())


@pytest.mark.parametrize("seed", range(100))
def test_strip_planted_gives_back_the_original(seed: int) -> None:
    text, _ = plant_phi(NOTE, random.Random(seed), AS_OF, sentences=3)
    assert strip_planted(text) == NOTE


def test_strip_planted_leaves_an_unplanted_note_alone() -> None:
    assert strip_planted(NOTE) == NOTE
