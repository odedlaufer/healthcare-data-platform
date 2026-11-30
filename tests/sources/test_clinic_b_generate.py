"""FR-SRC3: Clinic B is a re-keyed, noisy sample of Hospital A plus unique patients, with exact
ground truth."""

from collections import Counter
from datetime import date
from typing import Any

import pytest

from sources.clinic_b.generate import generate
from sources.clinic_b.noise import NOISE_LEVELS, Demographics, NoiseRates
from sources.clinic_b.patients import demographics, is_living

AS_OF = date(2026, 11, 1)
NO_NOISE = NoiseRates(typo=0, nickname=0, address_change=0, transposed_date=0, missing_phone=0)


def _person(n: int) -> Demographics:
    return Demographics(
        given_name=f"Given{n}",
        family_name=f"Family{n}",
        birth_date=date(1950 + n % 50, 1 + n % 12, 1 + n % 28),
        sex="female" if n % 2 else "male",
        address_line=f"{n} Main St",
        city="Boston",
        state="MA",
        postal_code="02101",
        phone=f"555-000-{n:04d}",
    )


HOSPITAL_A = [(f"a-{n:04d}", _person(n)) for n in range(200)]
UNIQUE = [_person(10_000 + n) for n in range(100)]


def _run(seed: int = 7, rates: NoiseRates = NO_NOISE, sample_rate: float = 0.15) -> Any:
    return generate(HOSPITAL_A, UNIQUE, sample_rate, rates, seed, AS_OF)


# --- FHIR Patient -> Demographics --------------------------------------------------------

SYNTHEA_PATIENT: dict[str, Any] = {
    "resourceType": "Patient",
    "name": [
        {"use": "maiden", "family": "Smith", "given": ["Gwyn"]},
        {"use": "official", "family": "Runolfsson", "given": ["Gwyn", "Ima"]},
    ],
    "gender": "female",
    "birthDate": "1987-03-09",
    "telecom": [
        {"system": "email", "value": "gwyn@example.com"},
        {"system": "phone", "value": "555-470-8293", "use": "home"},
    ],
    "address": [
        {"line": ["1073 Gerlach Ferry"], "city": "Amherst", "state": "MA", "postalCode": "01002"}
    ],
}


def test_reads_official_name_first_given_and_home_phone() -> None:
    assert demographics(SYNTHEA_PATIENT) == Demographics(
        given_name="Gwyn",
        family_name="Runolfsson",
        birth_date=date(1987, 3, 9),
        sex="female",
        address_line="1073 Gerlach Ferry",
        city="Amherst",
        state="MA",
        postal_code="01002",
        phone="555-470-8293",
    )


def test_missing_fields_become_empty_or_none() -> None:
    sparse = {"resourceType": "Patient", "birthDate": "2001-05-20", "name": [{"given": ["Ana"]}]}
    person = demographics(sparse)
    assert (person.given_name, person.family_name, person.sex) == ("Ana", "", "unknown")
    assert (person.address_line, person.city, person.postal_code, person.phone) == (
        "",
        "",
        "",
        None,
    )


def test_falls_back_to_any_phone_when_none_is_home() -> None:
    patient = {**SYNTHEA_PATIENT, "telecom": [{"system": "phone", "value": "555-111-2222"}]}
    assert demographics(patient).phone == "555-111-2222"


@pytest.mark.parametrize(
    ("extra", "living"),
    [
        ({}, True),
        ({"deceasedDateTime": "2020-01-01T00:00:00Z"}, False),
        ({"deceasedBoolean": True}, False),
    ],
)
def test_only_living_patients(extra: dict[str, Any], living: bool) -> None:
    assert is_living({**SYNTHEA_PATIENT, **extra}) is living


# --- generator ---------------------------------------------------------------------------


def test_sizes_follow_the_prd_ratios() -> None:
    patients, truth = _run()
    linked = [link for link in truth if link.hospital_a_id is not None]
    assert len(linked) == 30
    assert len(patients) == len(truth) == 60


def test_ids_are_sequential_and_match_truth() -> None:
    patients, truth = _run()
    ids = [patient.clinic_b_id for patient in patients]
    assert ids == [f"CB{n:06d}" for n in range(1, 61)]
    assert ids == [link.clinic_b_id for link in truth]


def test_truth_points_at_the_right_hospital_a_person() -> None:
    patients, truth = _run()
    hospital = dict(HOSPITAL_A)
    for patient, link in zip(patients, truth, strict=True):
        if link.hospital_a_id is None:
            assert patient.demographics in UNIQUE
        else:
            assert patient.demographics == hospital[link.hospital_a_id]


def test_each_hospital_a_patient_is_sampled_at_most_once() -> None:
    _, truth = _run()
    counts = Counter(link.hospital_a_id for link in truth if link.hospital_a_id)
    assert max(counts.values()) == 1


def test_shared_and_unique_patients_are_interleaved() -> None:
    _, truth = _run()
    first_half = [link.hospital_a_id is None for link in truth[:30]]
    assert 5 < sum(first_half) < 25


def test_unique_patients_get_noise_too() -> None:
    _, truth = _run(rates=NOISE_LEVELS["high"])
    assert any(link.noise for link in truth if link.hospital_a_id is None)
    assert any(link.noise for link in truth if link.hospital_a_id is not None)


def test_noise_in_truth_explains_every_difference() -> None:
    patients, truth = _run(rates=NOISE_LEVELS["high"])
    originals = dict(HOSPITAL_A)
    for patient, link in zip(patients, truth, strict=True):
        if link.hospital_a_id is None:
            continue
        original = originals[link.hospital_a_id]
        changed = {
            field
            for field in Demographics.__dataclass_fields__
            if getattr(original, field) != getattr(patient.demographics, field)
        }
        assert changed == {noise.field for noise in link.noise}


def test_same_seed_same_output_and_input_order_does_not_matter() -> None:
    first = _run(seed=3)
    reordered = generate(list(reversed(HOSPITAL_A)), UNIQUE, 0.15, NO_NOISE, 3, AS_OF)
    assert first == _run(seed=3) == reordered
    assert first != _run(seed=4)


@pytest.mark.parametrize("rate", [0.0, 1.5])
def test_sample_rate_must_be_a_fraction(rate: float) -> None:
    with pytest.raises(ValueError, match="sample_rate"):
        _run(sample_rate=rate)


def test_needs_enough_unique_patients() -> None:
    with pytest.raises(ValueError, match="need 160 unique patients"):
        _run(sample_rate=0.8)
