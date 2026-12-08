"""Deterministic PHI detectors: regular expressions and a patient's own identifiers (FR-DE4,
FR-DE5).

They run in three places. Scrubbing adds them to Presidio's findings, so a format they know is
removed whatever the language model makes of it. After scrubbing they run again on the
scrubbed note, and a note in which anything is still found is dropped. The leak scan runs them
over the de-identified zone after every build. They are plain ``re``, so they are fast enough
for every run and need no model.

The formats are the common written forms, not the planting generator's templates: US phone
numbers, SSNs, e-mail addresses, record numbers after a label (MRN, chart, record) or with a
letter prefix, dates written as numbers or with a month name, street addresses, and ages over
89. Known identifiers are the patient's own names, record number, phone and address from the
raw record, matched as whole words.
"""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
    r"|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
_STREET = (
    r"(?:Street|St|Avenue|Ave|Road|Rd|Lane|Ln|Drive|Dr|Way|Court|Ct|Boulevard|Blvd|Place|Pl"
    r"|Terrace|Ter|Circle|Cir|Parkway|Pkwy|Highway|Hwy)"
)

# Entity type: patterns. A pattern with a group marks the group; otherwise the whole match.
PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "PHONE_NUMBER": (
        re.compile(r"(?<![\w-])(?:\+?1[ .-]?)?(?:\(\d{3}\) ?|\d{3}[ .-])\d{3}[ .-]\d{4}(?![\w-])"),
    ),
    "US_SSN": (re.compile(r"(?<![\w-])\d{3}-\d{2}-\d{4}(?![\w-])"),),
    "EMAIL_ADDRESS": (re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"),),
    "MRN": (
        re.compile(
            r"\b(?:MRN|MR#|chart|medical record|record)(?:\s*(?:#|no\.?|number))?\s*:?\s*"
            r"([A-Z]{0,3}-?\d{5,10})\b",
            re.IGNORECASE,
        ),
        re.compile(r"\b(?!NDA|BLA)[A-Z]{2,3}-?\d{6,8}\b"),  # not FDA application numbers
    ),
    "DATE_TIME": (
        re.compile(r"(?<![\w/.-])\d{1,2}/\d{1,2}/(?:\d{4}|\d{2})(?![\w/.-])"),
        re.compile(
            r"\b\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?\b"
        ),
        re.compile(rf"\b{_MONTH}\.? \d{{1,2}}(?:st|nd|rd|th)?,? \d{{4}}\b", re.IGNORECASE),
        re.compile(rf"\b\d{{1,2}} {_MONTH}\.?,? \d{{4}}\b", re.IGNORECASE),
    ),
    "STREET_ADDRESS": (re.compile(rf"(?<![#\w])\d{{1,6}} (?:[A-Z][a-z]+ ){{1,3}}{_STREET}\b\.?"),),
    "AGE_90_PLUS": (re.compile(r"\b(9\d|1[0-4]\d)(?=[ -]?(?:years?|yrs?|y/?o)\b)", re.IGNORECASE),),
}


@dataclass(frozen=True, slots=True)
class Span:
    entity: str
    start: int
    end: int


def pattern_spans(text: str) -> Iterator[Span]:
    for entity, patterns in PATTERNS.items():
        for pattern in patterns:
            for match in pattern.finditer(text):
                group = 1 if pattern.groups else 0
                yield Span(entity, match.start(group), match.end(group))


# A patient's own identifiers ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PatientIdentifiers:
    """What the raw record says about the note's patient."""

    given_names: str | None = None
    family_name: str | None = None
    mrn: str | None = None
    phone: str | None = None
    address_line: str | None = None
    city: str | None = None

    def values(self) -> dict[str, set[str]]:
        """Entity type: the values to find. Synthea's names carry digits (Maria218); each name
        is also looked for without them."""
        names: set[str] = set()
        for name in f"{self.given_names or ''} {self.family_name or ''}".split():
            names.add(name)
            letters = re.sub(r"\d+$", "", name)
            if len(letters) >= 2:
                names.add(letters)
        found = {
            "PERSON": names,
            "MRN": {self.mrn} if self.mrn else set(),
            "PHONE_NUMBER": {self.phone} if self.phone else set(),
            "LOCATION": {v for v in (self.address_line, self.city) if v},
        }
        return {entity: {v for v in values if len(v) >= 2} for entity, values in found.items()}


def known_pattern(values: Iterable[str]) -> re.Pattern[str] | None:
    """One case-insensitive whole-word pattern for the values, longest first."""
    ordered = sorted(set(values), key=len, reverse=True)
    if not ordered:
        return None
    return re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, ordered)) + r")(?!\w)", re.IGNORECASE)


def known_spans(text: str, patient: PatientIdentifiers) -> Iterator[Span]:
    for entity, values in patient.values().items():
        pattern = known_pattern(values)
        if pattern is not None:
            for match in pattern.finditer(text):
                yield Span(entity, match.start(), match.end())


def detect(text: str, patient: PatientIdentifiers | None = None) -> list[Span]:
    """Every deterministic finding in the text, ordered by position."""
    spans = list(pattern_spans(text))
    if patient is not None:
        spans += known_spans(text, patient)
    return sorted(spans, key=lambda s: (s.start, -s.end, s.entity))
