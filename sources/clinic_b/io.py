"""Inputs and outputs of the Clinic B generator (FR-SRC3).

Hospital A patients are read from its FHIR server, unique patients from a separate Synthea run.
Clinic B's file uses the conventions of an older practice system, which the matcher's
standardisation (FR-MPI1) has to handle: upper-case text, US dates (MM/DD/YYYY), one-letter
sex codes and digits-only phone numbers. The ground truth is written next to it.
"""

import csv
import json
from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx

from sources.clinic_b.generate import ClinicBPatient, TruthLink
from sources.clinic_b.noise import Demographics
from sources.clinic_b.patients import demographics, is_living

CLINIC_B_COLUMNS = (
    "mrn",
    "first_name",
    "last_name",
    "dob",
    "sex",
    "street",
    "city",
    "state",
    "zip",
    "phone",
)
TRUTH_COLUMNS = ("clinic_b_mrn", "hospital_a_patient_id", "noise")
PATIENT_ELEMENTS = "name,gender,birthDate,telecom,address,deceasedDateTime,deceasedBoolean"
_SEX_CODES = {"male": "M", "female": "F"}


def fetch_hospital_a(client: httpx.Client, page_size: int = 200) -> list[tuple[str, Demographics]]:
    """Every living Patient on the FHIR server, as (resource id, demographics), following the
    search result's ``next`` links."""
    people: list[tuple[str, Demographics]] = []
    url: str | None = f"Patient?_count={page_size}&_elements={PATIENT_ELEMENTS}"
    while url:
        response = client.get(url)
        response.raise_for_status()
        bundle: dict[str, Any] = response.json()
        for entry in bundle.get("entry", []):
            patient = entry["resource"]
            if is_living(patient):
                people.append((str(patient["id"]), demographics(patient)))
        url = next(
            (link["url"] for link in bundle.get("link", []) if link.get("relation") == "next"),
            None,
        )
    return people


def read_synthea_patients(directory: Path) -> list[Demographics]:
    """Living patients from a Synthea FHIR output directory, in file-name order."""
    people = []
    for path in sorted(directory.glob("*.json")):
        if path.name.startswith(("hospitalInformation", "practitionerInformation")):
            continue
        bundle = json.loads(path.read_text())
        patient = next(
            entry["resource"]
            for entry in bundle["entry"]
            if entry["resource"]["resourceType"] == "Patient"
        )
        if is_living(patient):
            people.append(demographics(patient))
    return people


def clinic_b_row(patient: ClinicBPatient) -> dict[str, str]:
    """One row of Clinic B's file, in the practice system's own conventions."""
    person = patient.demographics
    return {
        "mrn": patient.clinic_b_id,
        "first_name": person.given_name.upper(),
        "last_name": person.family_name.upper(),
        "dob": person.birth_date.strftime("%m/%d/%Y"),
        "sex": _SEX_CODES.get(person.sex, "U"),
        "street": person.address_line.upper(),
        "city": person.city.upper(),
        "state": person.state.upper(),
        "zip": person.postal_code,
        "phone": "".join(char for char in person.phone or "" if char.isdigit()),
    }


def _write_csv(path: Path, columns: tuple[str, ...], rows: Iterable[dict[str, str]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
            count += 1
    return count


def write_clinic_b(path: Path, patients: Iterable[ClinicBPatient]) -> int:
    return _write_csv(path, CLINIC_B_COLUMNS, (clinic_b_row(patient) for patient in patients))


def write_truth(path: Path, truth: Iterable[TruthLink]) -> int:
    rows = (
        {
            "clinic_b_mrn": link.clinic_b_id,
            "hospital_a_patient_id": link.hospital_a_id or "",
            "noise": json.dumps([asdict(noise) for noise in link.noise], separators=(",", ":")),
        }
        for link in truth
    )
    return _write_csv(path, TRUTH_COLUMNS, rows)
