"""FR-SRC2: the HAPI loader orders files, writes idempotently and reports every failure."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from sources.fhir_load import (
    FhirLoader,
    as_idempotent,
    patient_files,
    repair_null_references,
    run,
    shared_files,
    summarise,
)

BASE_URL = "http://hapi.test/fhir"


def _bundle(kind: str, resources: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "resourceType": "Bundle",
        "type": kind,
        "entry": [
            {
                "fullUrl": f"urn:uuid:{resource.get('id', 'none')}",
                "resource": resource,
                "request": {"method": "POST", "url": resource["resourceType"]},
            }
            for resource in resources
        ],
    }


def _ok(request: httpx.Request) -> httpx.Response:
    sent = json.loads(request.content)
    entries = [{"response": {"status": "201 Created"}} for _ in sent["entry"]]
    return httpx.Response(200, json={"resourceType": "Bundle", "entry": entries})


@pytest.fixture
def synthea_dir(tmp_path: Path) -> Path:
    org = _bundle("batch", [{"resourceType": "Organization", "id": "org-1"}])
    practitioner = _bundle("batch", [{"resourceType": "Practitioner", "id": "pr-1"}])
    (tmp_path / "hospitalInformation.json").write_text(json.dumps(org))
    (tmp_path / "practitionerInformation.json").write_text(json.dumps(practitioner))
    for name in ("Carla_Diaz_c3.json", "Abe_Lowe_a1.json", "Bea_Ng_b2.json"):
        patient = {"resourceType": "Patient", "id": name.removesuffix(".json")}
        (tmp_path / name).write_text(json.dumps(_bundle("transaction", [patient])))
    return tmp_path


def _loader(handler: Any, retries: int = 3) -> FhirLoader:
    return FhirLoader(
        BASE_URL, retries=retries, backoff_seconds=0, transport=httpx.MockTransport(handler)
    )


# --- file selection ----------------------------------------------------------------------


def test_shared_files_come_in_dependency_order(synthea_dir: Path) -> None:
    assert [p.name for p in shared_files(synthea_dir)] == [
        "hospitalInformation.json",
        "practitionerInformation.json",
    ]


def test_shared_files_are_required(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="hospital and one practitioner"):
        shared_files(tmp_path)


def test_patient_files_are_sorted_and_limited(synthea_dir: Path) -> None:
    assert [p.name for p in patient_files(synthea_dir)] == [
        "Abe_Lowe_a1.json",
        "Bea_Ng_b2.json",
        "Carla_Diaz_c3.json",
    ]
    assert [p.name for p in patient_files(synthea_dir, limit=2)] == [
        "Abe_Lowe_a1.json",
        "Bea_Ng_b2.json",
    ]


# --- idempotent transactions -------------------------------------------------------------


def test_posts_become_puts_on_the_resource_id() -> None:
    bundle = _bundle("transaction", [{"resourceType": "Patient", "id": "p-1"}])
    converted = as_idempotent(bundle)
    assert converted["entry"][0]["request"] == {"method": "PUT", "url": "Patient/p-1"}
    assert converted["entry"][0]["fullUrl"] == "urn:uuid:p-1"
    assert bundle["entry"][0]["request"]["method"] == "POST"


def test_entries_without_an_id_stay_posts() -> None:
    bundle = _bundle("transaction", [{"resourceType": "Observation"}])
    assert as_idempotent(bundle)["entry"][0]["request"] == {"method": "POST", "url": "Observation"}


# --- posting -----------------------------------------------------------------------------


def test_post_bundle_counts_written_resources() -> None:
    bundle = _bundle("transaction", [{"resourceType": "Patient", "id": "p-1"}] * 3)
    assert _loader(_ok).post_bundle(bundle) == 3


def test_failed_batch_entry_is_an_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        entries = [{"response": {"status": "201 Created"}}, {"response": {"status": "400 Bad"}}]
        return httpx.Response(200, json={"resourceType": "Bundle", "entry": entries})

    with pytest.raises(RuntimeError, match="1 failed entries, first: entry 1: 400 Bad"):
        _loader(handler).post_bundle(_bundle("batch", []))


def test_rejected_transaction_reports_server_diagnostics() -> None:
    outcome = {"resourceType": "OperationOutcome", "issue": [{"diagnostics": "bad reference"}]}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json=outcome)

    with pytest.raises(RuntimeError, match="HTTP 400: bad reference"):
        _loader(handler).post_bundle(_bundle("transaction", []))


def test_non_json_error_body_is_reported() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="<html>boom</html>")

    with pytest.raises(RuntimeError, match="HTTP 500: <html>boom</html>"):
        _loader(handler).post_bundle(_bundle("transaction", []))


def test_transient_failures_are_retried() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("refused")
        if len(calls) == 2:
            return httpx.Response(503)
        return _ok(request)

    assert _loader(handler).post_bundle(_bundle("transaction", [{"resourceType": "Patient"}])) == 1
    assert len(calls) == 3


@pytest.mark.parametrize("failure", ["status", "transport"])
def test_retries_give_up_after_the_last_attempt(failure: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if failure == "transport":
            raise httpx.ReadTimeout("slow")
        return httpx.Response(504)

    with pytest.raises(RuntimeError, match=r"HTTP 504|transport error"):
        _loader(handler, retries=2).post_bundle(_bundle("transaction", []))


def test_load_file_returns_the_error_instead_of_raising(synthea_dir: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"issue": [{"diagnostics": "invalid"}]})

    result = _loader(handler).load_file(synthea_dir / "Abe_Lowe_a1.json", idempotent=True)
    assert (result.file, result.resources, result.error) == (
        "Abe_Lowe_a1.json",
        0,
        "HTTP 422: invalid",
    )


# --- run ---------------------------------------------------------------------------------


def test_run_loads_shared_files_first_then_patients_as_puts(synthea_dir: Path) -> None:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return _ok(request)

    results = run(synthea_dir, BASE_URL, workers=1, transport=httpx.MockTransport(handler))
    first_types = [bundle["entry"][0]["resource"]["resourceType"] for bundle in sent]
    assert first_types == ["Organization", "Practitioner", "Patient", "Patient", "Patient"]
    methods = [bundle["entry"][0]["request"]["method"] for bundle in sent]
    assert methods == ["POST", "POST", "PUT", "PUT", "PUT"]
    assert all(result.error is None for result in results)


def test_run_stops_before_patients_when_a_shared_file_fails(synthea_dir: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"issue": [{"diagnostics": "no"}]})

    results = run(synthea_dir, BASE_URL, transport=httpx.MockTransport(handler), backoff_seconds=0)
    assert [result.file for result in results] == [
        "hospitalInformation.json",
        "practitionerInformation.json",
    ]


def test_summary_counts_files_resources_and_failures(synthea_dir: Path) -> None:
    results = run(synthea_dir, BASE_URL, limit=2, transport=httpx.MockTransport(_ok))
    summary = summarise(results, seconds=2.0)
    assert summary == {
        "files": 4,
        "failed_files": 0,
        "resources": 4,
        "seconds": 2.0,
        "resources_per_second": 2.0,
        "repaired_references": 0,
        "first_errors": [],
    }


# --- Synthea null-identifier references --------------------------------------------------

NULL_LOCATION = "Location?identifier=https://github.com/synthetichealth/synthea|null"


def test_null_identifier_references_become_display_only() -> None:
    encounter = {
        "resourceType": "Encounter",
        "id": "e-1",
        "location": [{"location": {"reference": NULL_LOCATION, "display": "Clinic"}}],
        "serviceProvider": {"reference": "Organization?identifier=https://x|org-1"},
    }
    procedure = {"resourceType": "Procedure", "id": "p-1", "location": {"reference": NULL_LOCATION}}
    bundle = _bundle("transaction", [encounter, procedure])

    repaired, count = repair_null_references(bundle)
    entries = [entry["resource"] for entry in repaired["entry"]]
    assert count == 2
    assert entries[0]["location"][0]["location"] == {"display": "Clinic"}
    assert entries[1]["location"] == {"display": "Unknown location"}
    assert entries[0]["serviceProvider"] == {"reference": "Organization?identifier=https://x|org-1"}
    assert bundle["entry"][0]["resource"]["location"][0]["location"]["reference"] == NULL_LOCATION


def test_bundles_without_null_references_are_unchanged() -> None:
    bundle = _bundle("transaction", [{"resourceType": "Patient", "id": "p-1"}])
    assert repair_null_references(bundle) == (bundle, 0)


def test_repairs_are_counted_in_the_load_result(tmp_path: Path) -> None:
    procedure = {"resourceType": "Procedure", "id": "p-1", "location": {"reference": NULL_LOCATION}}
    path = tmp_path / "Ann_Lee_x.json"
    path.write_text(json.dumps(_bundle("transaction", [procedure])))
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return _ok(request)

    result = _loader(handler).load_file(path, idempotent=True)
    assert (result.error, result.repaired_references) == (None, 1)
    assert sent[0]["entry"][0]["resource"]["location"] == {"display": "Unknown location"}
