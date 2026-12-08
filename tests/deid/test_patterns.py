"""FR-DE4 and FR-DE5: the deterministic detectors find the common written forms of PHI and the
patient's own identifiers, and leave clinical text alone."""

import pytest

from deid.patterns import PatientIdentifiers, Span, detect, known_pattern


def _found(text: str, patient: PatientIdentifiers | None = None) -> list[tuple[str, str]]:
    return [(s.entity, text[s.start : s.end]) for s in detect(text, patient)]


@pytest.mark.parametrize(
    "phone",
    ["(617) 555-0123", "617-555-0123", "617.555.0123", "+1 617 555 0123", "1-617-555-0123"],
)
def test_phone_formats(phone: str) -> None:
    assert ("PHONE_NUMBER", phone) in _found(f"Call {phone} today.")


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("under MRN 00012345.", "00012345"),
        ("chart HA-0012345,", "HA-0012345"),
        ("(MRN MR012345)", "MR012345"),
        ("Medical record number: 7654321", "7654321"),
        ("record # 123456", "123456"),
    ],
)
def test_record_numbers_after_a_label_or_with_a_prefix(text: str, value: str) -> None:
    assert ("MRN", value) in _found(text)


@pytest.mark.parametrize(
    "value",
    [
        "03/14/2021",
        "3/4/21",
        "2021-03-14",
        "2021-03-14T08:30:00Z",
        "March 14, 2021",
        "Mar 4 2021",
        "14 Mar 2021",
        "4 September 2021",
    ],
)
def test_dates(value: str) -> None:
    assert ("DATE_TIME", value) in _found(f"Seen on {value} for review.")


@pytest.mark.parametrize(
    ("text", "entity", "value"),
    [
        ("SSN 123-45-6789 on file", "US_SSN", "123-45-6789"),
        ("write to maria.chen@example.org.", "EMAIL_ADDRESS", "maria.chen@example.org"),
        ("lives at 42 Elm Tree Rd near", "STREET_ADDRESS", "42 Elm Tree Rd"),
        ("a 92 year-old female", "AGE_90_PLUS", "92"),
        ("aged 101 years", "AGE_90_PLUS", "101"),
    ],
)
def test_other_identifiers(text: str, entity: str, value: str) -> None:
    assert (entity, value) in _found(text)


@pytest.mark.parametrize(
    "text",
    [
        "Hydrochlorothiazide 25 MG Oral Tablet, take 1 tablet daily.",
        "Hemoglobin A1c/Hemoglobin.total in Blood 6.2 %",
        "a 45 year-old non-hispanic white female",
        "Blood pressure 120/80 mm[Hg]; LOINC 8480-6.",
        "SNOMED 44054006: Diabetes mellitus type 2.",
        "<PERSON> can be reached at <PHONE_NUMBER>.",
        "NDA020503 200 ACTUAT albuterol 0.09 MG/ACTUAT Metered Dose Inhaler [Proventil]",
        "BLA125057 1 ML adalimumab 40 MG/ML Prefilled Syringe",
        "GI #1 Tube Place Check",
        "20 Gauge Dressing Change",
    ],
)
def test_clinical_text_is_left_alone(text: str) -> None:
    assert _found(text) == []


PATIENT = PatientIdentifiers(
    given_names="Maria218 Sofia44",
    family_name="Bahringer146",
    mrn="a1b2c3d4-0000",
    phone="555-123-4567",
    address_line="12 Main St",
    city="Boston",
)


def test_the_patients_own_identifiers() -> None:
    text = "Maria218 Bahringer146 (Maria) from boston, 12 Main St, id A1B2C3D4-0000."
    found = _found(text, PATIENT)
    for entity, value in [
        ("PERSON", "Maria218"),
        ("PERSON", "Bahringer146"),
        ("PERSON", "Maria"),
        ("LOCATION", "boston"),
        ("LOCATION", "12 Main St"),
        ("MRN", "A1B2C3D4-0000"),
    ]:
        assert (entity, value) in found


def test_known_names_match_whole_words_only() -> None:
    assert _found("Mariana is not Maria.", PatientIdentifiers(given_names="Maria")) == [
        ("PERSON", "Maria")
    ]


def test_known_pattern_prefers_the_longest_value() -> None:
    pattern = known_pattern(["Maria", "Maria218"])
    assert pattern is not None
    match = pattern.search("seen Maria218 today")
    assert match is not None
    assert match.group() == "Maria218"
    assert known_pattern([]) is None


def test_spans_are_ordered_by_position() -> None:
    spans = detect("617-555-0123 then 03/14/2021")
    assert spans == sorted(spans, key=lambda s: s.start)
    assert all(isinstance(s, Span) for s in spans)
