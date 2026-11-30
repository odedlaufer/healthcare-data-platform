"""Plant synthetic PHI into clinical note text, recording exactly where each value went
(FR-SRC4).

Each planted value is a realistic identifier in one of several real-world formats: a person's
name, a phone number in the fictional 555-01XX range, a medical record number, or a date. The
values sit inside short clinical sentences, each inserted as its own line at a line start, so
the original note is unchanged around them. Every value is returned with its exact character
offsets in the new text: the answer key for the de-identification leak scan (FR-DE5).
"""

import random
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from string import Formatter


class PhiKind(StrEnum):
    NAME = "name"
    PHONE = "phone"
    MRN = "mrn"
    DATE = "date"


@dataclass(frozen=True, slots=True)
class PlantedPhi:
    """One planted value; ``text[start:end] == value`` in the note it was planted in."""

    kind: PhiKind
    value: str
    start: int
    end: int


# Clinical sentences with PHI slots. The slot name is the kind of value it takes.
TEMPLATES = (
    "Patient's daughter {name} can be reached at {phone}.",
    "Records received from outside facility under MRN {mrn}.",
    "Previously seen on {date} for the same complaint.",
    "Discussed the plan with spouse {name}, who agrees.",
    "Callback number on file: {phone}.",
    "Prior admission on {date}, chart {mrn}.",
    "Follow-up booked for {date}; questions to {name} at {phone}.",
    "Referred by Dr. {name} (MRN {mrn}).",
)

_GIVEN = ("Maria", "James", "Linda", "Robert", "Aisha", "Wei", "Sofia", "Daniel", "Priya", "Omar")
_FAMILY = ("Alvarez", "Brennan", "Chen", "Dubois", "Eriksen", "Fofana", "Gupta", "Haddad", "Ito")
_PHONE_FORMATS = ("({area}) 555-01{line:02d}", "{area}-555-01{line:02d}", "{area}.555.01{line:02d}")
_AREA_CODES = ("617", "508", "781", "978", "413")
_MRN_FORMATS = ("{n:08d}", "HA-{n:07d}", "MR{n:06d}")
_DATE_FORMATS = ("%m/%d/%Y", "%B %d, %Y", "%Y-%m-%d", "%d %b %Y")
_DATE_WINDOW_DAYS = 3650


def _value(kind: PhiKind, rng: random.Random, as_of: date) -> str:
    if kind is PhiKind.NAME:
        return f"{rng.choice(_GIVEN)} {rng.choice(_FAMILY)}"
    if kind is PhiKind.PHONE:
        return rng.choice(_PHONE_FORMATS).format(
            area=rng.choice(_AREA_CODES), line=rng.randint(0, 99)
        )
    if kind is PhiKind.MRN:
        return rng.choice(_MRN_FORMATS).format(n=rng.randint(1, 999_999))
    day = as_of - timedelta(days=rng.randint(0, _DATE_WINDOW_DAYS))
    return day.strftime(rng.choice(_DATE_FORMATS))


def _sentence(rng: random.Random, as_of: date) -> tuple[str, list[PlantedPhi]]:
    """A filled template and its values, with offsets relative to the sentence."""
    text = ""
    planted: list[PlantedPhi] = []
    for literal, slot, _, _ in Formatter().parse(rng.choice(TEMPLATES)):
        text += literal
        if slot is None:
            continue
        kind = PhiKind(slot)
        value = _value(kind, rng, as_of)
        planted.append(PlantedPhi(kind, value, len(text), len(text) + len(value)))
        text += value
    return text, planted


PLANTED_LINE_PREFIXES = tuple(template.split("{")[0] for template in TEMPLATES)


def strip_planted(text: str) -> str:
    """Remove lines planted by ``plant_phi`` (they start with a template's fixed opening),
    giving back the original note. Lets planting be re-run without planting twice."""
    lines = text.split("\n")
    return "\n".join(line for line in lines if not line.startswith(PLANTED_LINE_PREFIXES))


def plant_phi(
    text: str, rng: random.Random, as_of: date, sentences: int = 2
) -> tuple[str, tuple[PlantedPhi, ...]]:
    """Insert ``sentences`` PHI sentences into ``text``, each as its own line at a line start.
    Returns the new text and every planted value with its offsets in that text."""
    line_starts = [0, *(i + 1 for i, char in enumerate(text) if char == "\n")]
    positions = sorted(rng.choice(line_starts) for _ in range(sentences))
    parts: list[str] = []
    planted: list[PlantedPhi] = []
    cursor = 0
    length = 0
    for position in positions:
        parts.append(text[cursor:position])
        length += position - cursor
        sentence, values = _sentence(rng, as_of)
        planted += [PlantedPhi(v.kind, v.value, v.start + length, v.end + length) for v in values]
        parts.append(sentence + "\n")
        length += len(sentence) + 1
        cursor = position
    parts.append(text[cursor:])
    return "".join(parts), tuple(planted)
