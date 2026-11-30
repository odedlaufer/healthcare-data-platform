"""Build Clinic B's patient list and the ground truth that links it to Hospital A (FR-SRC3).

Clinic B shares a sample of Hospital A's patients, each re-keyed and given noise, and adds the
same number of patients Hospital A has never seen (ADR-007: the PRD's ratios at any scale).
Unique patients get the same noise, so nothing but the matcher's evidence tells a shared
patient from a unique one. Records are shuffled before Clinic B ids are assigned, so ids leak
nothing either. The same inputs and seed always give the same output.
"""

import random
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from sources.clinic_b.noise import Demographics, Noise, NoiseRates, apply_noise


@dataclass(frozen=True, slots=True)
class ClinicBPatient:
    clinic_b_id: str
    demographics: Demographics


@dataclass(frozen=True, slots=True)
class TruthLink:
    """Ground truth for one Clinic B patient. ``hospital_a_id`` is None for a unique patient."""

    clinic_b_id: str
    hospital_a_id: str | None
    noise: tuple[Noise, ...]


def generate(
    hospital_a: Sequence[tuple[str, Demographics]],
    unique: Sequence[Demographics],
    sample_rate: float,
    rates: NoiseRates,
    seed: int,
    as_of: date,
) -> tuple[list[ClinicBPatient], list[TruthLink]]:
    """Sample ``sample_rate`` of the Hospital A patients (id, demographics), add as many unique
    patients, apply noise to all of them, shuffle, and assign Clinic B ids."""
    if not 0.0 < sample_rate <= 1.0:
        raise ValueError(f"sample_rate must be in (0, 1], got {sample_rate}")
    rng = random.Random(seed)  # noqa: S311 - simulation, not security
    ordered = sorted(hospital_a, key=lambda item: item[0])
    shared = rng.sample(ordered, k=round(len(ordered) * sample_rate))
    if len(unique) < len(shared):
        raise ValueError(f"need {len(shared)} unique patients, got {len(unique)}")

    people: list[tuple[str | None, Demographics]] = [*shared]
    people += [(None, person) for person in unique[: len(shared)]]
    rng.shuffle(people)

    patients: list[ClinicBPatient] = []
    truth: list[TruthLink] = []
    for number, (hospital_a_id, person) in enumerate(people, 1):
        clinic_b_id = f"CB{number:06d}"
        noisy, noise = apply_noise(person, rates, rng, as_of)
        patients.append(ClinicBPatient(clinic_b_id, noisy))
        truth.append(TruthLink(clinic_b_id, hospital_a_id, noise))
    return patients, truth
