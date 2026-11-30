"""FR-SRC3: Clinic B reads Hospital A from FHIR, writes its own file format and the truth."""

import csv
import json
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest

from sources.clinic_b.__main__ import main
from sources.clinic_b.generate import ClinicBPatient, TruthLink
from sources.clinic_b.io import (
    CLINIC_B_COLUMNS,
    TRUTH_COLUMNS,
    clinic_b_row,
    fetch_hospital_a,
    read_synthea_patients,
    write_clinic_b,
    write_truth,
)
from sources.clinic_b.noise import Demographics, Noise, NoiseKind

BASE_URL = "http://hapi.test/fhir/"


def _patient(patient_id: str, given: str, deceased: bool = False) -> dict[str, Any]:
    resource: dict[str, Any] = {
        "resourceType": "Patient",
        "id": patient_id,
        "name": [{"use": "official", "family": "Ortiz", "given": [given]}],
        "gender": "female",
        "birthDate": "1979-04-02",
        "telecom": [{"system": "phone", "value": "555-201-3344", "use": "home"}],
        "address": [{"line": ["9 Oak St"], "city": "Lowell", "state": "MA", "postalCode": "01850"}],
    }
    if deceased:
        resource["deceasedDateTime"] = "2020-01-01T00:00:00Z"
    return resource


def _hapi(pages: list[list[dict[str, Any]]]) -> httpx.MockTransport:
    """A FHIR server returning ``pages`` of Patients linked by ``next``."""

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "0"))
        links = []
        if page + 1 < len(pages):
            links.append({"relation": "next", "url": f"{BASE_URL}Patient?page={page + 1}"})
        entries = [{"resource": resource} for resource in pages[page]]
        return httpx.Response(200, json={"resourceType": "Bundle", "entry": entries, "link": links})

    return httpx.MockTransport(handler)


def _synthea_dir(path: Path, count: int) -> Path:
    path.mkdir(parents=True)
    (path / "hospitalInformation.json").write_text(json.dumps({"entry": []}))
    for n in range(count):
        bundle = {
            "entry": [
                {"resource": _patient(f"u-{n}", f"Unique{n}", deceased=n == 0)},
                {"resource": {"resourceType": "Encounter"}},
            ]
        }
        (path / f"Person{n:03d}.json").write_text(json.dumps(bundle))
    return path


PERSON = Demographics(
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


def test_fetch_follows_next_links_and_skips_the_deceased() -> None:
    pages = [
        [_patient("a-1", "Ann"), _patient("a-2", "Bea", deceased=True)],
        [_patient("a-3", "Cy")],
    ]
    with httpx.Client(base_url=BASE_URL, transport=_hapi(pages)) as client:
        people = fetch_hospital_a(client)
    assert [(pid, person.given_name) for pid, person in people] == [("a-1", "Ann"), ("a-3", "Cy")]


def test_fetch_raises_on_server_error() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(500))
    with (
        httpx.Client(base_url=BASE_URL, transport=transport) as client,
        pytest.raises(httpx.HTTPStatusError),
    ):
        fetch_hospital_a(client)


def test_reads_living_synthea_patients_in_file_order(tmp_path: Path) -> None:
    people = read_synthea_patients(_synthea_dir(tmp_path / "fhir", 4))
    assert [person.given_name for person in people] == ["Unique1", "Unique2", "Unique3"]


def test_clinic_b_row_uses_the_practice_system_conventions() -> None:
    assert clinic_b_row(ClinicBPatient("CB000001", PERSON)) == {
        "mrn": "CB000001",
        "first_name": "GWYN",
        "last_name": "RUNOLFSSON",
        "dob": "03/09/1987",
        "sex": "F",
        "street": "1073 GERLACH FERRY",
        "city": "AMHERST",
        "state": "MA",
        "zip": "01002",
        "phone": "5554708293",
    }


@pytest.mark.parametrize(("sex", "code"), [("male", "M"), ("female", "F"), ("other", "U")])
def test_sex_codes(sex: str, code: str) -> None:
    person = replace(PERSON, sex=sex, phone=None)
    row = clinic_b_row(ClinicBPatient("CB000002", person))
    assert (row["sex"], row["phone"]) == (code, "")


def test_writes_clinic_b_file_and_truth(tmp_path: Path) -> None:
    noise = (Noise(NoiseKind.MISSING_PHONE, "phone", "555-470-8293", ""),)
    patients = [ClinicBPatient("CB000001", PERSON), ClinicBPatient("CB000002", PERSON)]
    truth = [TruthLink("CB000001", "a-1", noise), TruthLink("CB000002", None, ())]
    assert write_clinic_b(tmp_path / "out" / "patients.csv", patients) == 2
    assert write_truth(tmp_path / "out" / "truth.csv", truth) == 2

    with (tmp_path / "out" / "patients.csv").open() as handle:
        rows = list(csv.DictReader(handle))
    assert tuple(rows[0]) == CLINIC_B_COLUMNS
    assert rows[0]["zip"] == "01002"

    with (tmp_path / "out" / "truth.csv").open() as handle:
        links = list(csv.DictReader(handle))
    assert tuple(links[0]) == TRUTH_COLUMNS
    assert links[1]["hospital_a_patient_id"] == ""
    assert json.loads(links[0]["noise"]) == [
        {"kind": "missing_phone", "field": "phone", "before": "555-470-8293", "after": ""}
    ]


def test_main_writes_both_files_and_a_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    hospital = [[_patient(f"a-{n:03d}", f"Hosp{n}") for n in range(20)]]
    unique_dir = _synthea_dir(tmp_path / "unique", 6)
    out = tmp_path / "clinic_b"
    argv = [
        "--fhir-url",
        BASE_URL,
        "--unique-dir",
        str(unique_dir),
        "--out",
        str(out),
        "--seed",
        "11",
        "--as-of",
        "20261101",
        "--sample-rate",
        "0.25",
    ]
    assert main(argv, transport=_hapi(hospital)) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["hospital_a_living"] == 20
    assert summary["clinic_b_patients"] == summary["truth_rows"] == 10
    assert summary["linked_to_hospital_a"] == 5
    assert (out / "patients.csv").read_text().count("\n") == 11
