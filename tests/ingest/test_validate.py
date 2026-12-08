"""FR-ING2: a deterministic sample is validated by HAPI; only real errors fail a resource."""

import json
from collections.abc import Iterator
from typing import Any

import httpx
import psycopg
import pytest
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn
from ingest import validate
from ingest.validate import (
    MESSAGE_ID,
    Issue,
    TypeResult,
    below_threshold,
    classify,
    generic_path,
    is_sampled,
    line_id,
    record,
    sample,
    strip_profiles,
    validate_manifest,
    validate_one,
    validate_run,
)

BASE_URL = "http://hapi.test/fhir/"
RACE = "Patient.extension[0].extension[0].value.ofType(Coding)"


def _issue(severity: str, message_id: str, expression: str, diagnostics: str = "") -> Any:
    return {
        "severity": severity,
        "code": "processing",
        "diagnostics": diagnostics,
        "expression": [expression],
        "extension": [{"url": MESSAGE_ID, "valueString": message_id}],
    }


def _outcome(*issues: Any) -> dict[str, Any]:
    return {"resourceType": "OperationOutcome", "issue": list(issues)}


# What HAPI 8.12 with US Core 6.1.0 answered for a Synthea Patient and DocumentReference.
UNKNOWN_RACE_SYSTEM = [
    _issue(
        "error",
        "Terminology_PassThrough_TX_Message",
        RACE,
        "CodeSystem is unknown and can't be validated: urn:oid:2.16.840.1.113883.6.238 for"
        " 'urn:oid:2.16.840.1.113883.6.238#2106-3'",
    ),
    _issue("error", "Terminology_TX_NoValid_12", RACE, "The Coding provided ... was not found"),
]
UNEXPANDABLE_LOINC = [
    _issue(
        "error",
        "Terminology_PassThrough_TX_Message",
        "DocumentReference.type",
        "Unable to expand ValueSet because CodeSystem could not be found: http://loinc.org",
    ),
    _issue("error", "Terminology_TX_NoValid_1_CC", "DocumentReference.type", "None of the codes"),
]
WARNING = _issue("warning", "Terminology_TX_Display_Wrong", "Observation.code.coding[0]", "x")
INFORMATION = _issue("information", "Terminology_TX_Confirm", "Patient.gender", "ok")


# Sampling ----------------------------------------------------------------------------------


def test_sampling_is_deterministic_and_near_the_rate() -> None:
    ids = [f"p-{n}" for n in range(20_000)]
    chosen = [i for i in ids if is_sampled("Patient", i, 7, 0.05)]
    assert chosen == [i for i in ids if is_sampled("Patient", i, 7, 0.05)]
    assert 0.04 < len(chosen) / len(ids) < 0.06
    assert chosen != [i for i in ids if is_sampled("Patient", i, 8, 0.05)]
    assert all(is_sampled("Patient", i, 7, 1.0) for i in ids[:100])


def test_sampling_depends_on_the_type() -> None:
    ids = [str(n) for n in range(2_000)]
    patients = {i for i in ids if is_sampled("Patient", i, 7, 0.1)}
    encounters = {i for i in ids if is_sampled("Encounter", i, 7, 0.1)}
    assert patients != encounters


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ('{"resourceType":"Patient","id":"p-1","meta":{"versionId":"1"}}', "p-1"),
        ('{"id": "m-1", "meta": {}, "resourceType": "Patient"}', "m-1"),
        ('{"resourceType":"Patient","id":"a\\"b"}', 'a"b'),  # parsed: the pattern skips escapes
        ('{"resourceType":"Patient"}', None),
        ("{not json", None),
    ],
)
def test_line_id(line: str, expected: str | None) -> None:
    assert line_id(line) == expected


def test_sample_skips_lines_without_an_id() -> None:
    lines = ['{"resourceType":"Patient","id":"p-1"}', "{not json", '{"resourceType":"Patient"}']
    assert list(sample(lines, "Patient", 1, 1.0)) == [("p-1", lines[0])]


# Classifying -------------------------------------------------------------------------------


def test_errors_on_an_unknown_code_system_are_terminology_unchecked() -> None:
    outcome = classify("Patient", "p-1", _outcome(*UNKNOWN_RACE_SYSTEM, INFORMATION))
    assert (outcome.failed, outcome.terminology_unchecked) == (False, True)


def test_errors_on_an_unexpandable_value_set_are_terminology_unchecked() -> None:
    outcome = classify("DocumentReference", "d-1", _outcome(*UNEXPANDABLE_LOINC))
    assert (outcome.failed, outcome.terminology_unchecked) == (False, True)


@pytest.mark.parametrize(
    "diagnostics",
    [
        "CodeSystem is unknown and can't be validated: http://loinc.org for 'http://loinc.org#1'",
        "Unable to expand ValueSet because CodeSystem could not be found: http://loinc.org",
        "Unable to expand ValueSet: cannot apply filters '[...]' because CodeSystem"
        " 'http://loinc.org' is ignored/not-present",
    ],
)
def test_every_wording_of_an_unavailable_code_system_is_recognised(diagnostics: str) -> None:
    issues = [
        _issue(
            "error", "Terminology_PassThrough_TX_Message", "DocumentReference.type", diagnostics
        ),
        _issue("error", "Terminology_TX_NoValid_1_CC", "DocumentReference.type", "None of"),
    ]
    outcome = classify("DocumentReference", "d-1", _outcome(*issues))
    assert (outcome.failed, outcome.terminology_unchecked) == (False, True)


def test_a_value_set_that_expands_to_nothing_still_fails() -> None:
    """What HAPI answers for a value set whose imports are missing: not excused, so a missing
    package shows up as failures instead of being hidden."""
    issue = _issue(
        "error",
        "Terminology_TX_NoValid_16",
        "Patient.extension[3].value.ofType(code)",
        "The value provided ('M') was not found in the value set 'Birth Sex' ... (error message ="
        " Unknown code 'M' for in-memory expansion of ValueSet ...)",
    )
    outcome = classify("Patient", "p-1", _outcome(issue))
    assert (outcome.failed, outcome.terminology_unchecked) == (True, False)


def test_a_wrong_code_in_a_known_code_system_fails() -> None:
    wrong = _issue(
        "error",
        "Terminology_TX_NoValid_16",
        "Patient.extension[3].value.ofType(code)",
        "The value provided ('X') is not in the value set",
    )
    outcome = classify("Patient", "p-1", _outcome(wrong))
    assert (outcome.failed, outcome.terminology_unchecked) == (True, False)


def test_an_unknown_code_system_does_not_excuse_other_elements() -> None:
    elsewhere = _issue("error", "Terminology_TX_NoValid_12", "Patient.maritalStatus", "not found")
    outcome = classify("Patient", "p-1", _outcome(*UNKNOWN_RACE_SYSTEM, elsewhere))
    assert (outcome.failed, outcome.terminology_unchecked) == (True, False)


def test_a_structural_error_fails() -> None:
    structural = _issue("error", "Validation_VAL_Profile_Minimum", "Patient", "name: minimum 1")
    outcome = classify("Patient", "p-1", _outcome(*UNKNOWN_RACE_SYSTEM, structural))
    assert (outcome.failed, outcome.terminology_unchecked) == (True, False)


def test_fatal_issues_fail() -> None:
    outcome = classify("Patient", "p-1", _outcome(_issue("fatal", "", "Patient", "bad")))
    assert outcome.failed


def test_warnings_pass_and_information_is_not_reported() -> None:
    outcome = classify("Observation", "o-1", _outcome(WARNING, INFORMATION))
    assert (outcome.failed, outcome.terminology_unchecked) == (False, False)
    assert outcome.issues == (
        Issue("warning", "processing", "Terminology_TX_Display_Wrong", "Observation.code.coding"),
    )


def test_an_issue_without_extensions_or_expression_is_still_classified() -> None:
    outcome = classify("Patient", "p-1", _outcome({"severity": "error", "code": "structure"}))
    assert outcome.failed
    assert outcome.issues == (Issue("error", "structure", "", ""),)


def test_generic_path_drops_list_indexes() -> None:
    assert generic_path(RACE) == "Patient.extension.extension.value.ofType(Coding)"


def test_type_result_counts_issues_and_resources() -> None:
    result = TypeResult("Patient")
    repeated = _issue("warning", "W", "Patient.name[0]")
    result.add(
        classify("Patient", "p-1", _outcome(repeated, _issue("warning", "W", "Patient.name[1]")))
    )
    result.add(classify("Patient", "p-2", _outcome(*UNKNOWN_RACE_SYSTEM)))
    result.add(classify("Patient", "p-3", _outcome(_issue("error", "X", "Patient"))))
    assert (result.sampled, result.passed, result.terminology_unchecked) == (3, 2, 1)
    warning = Issue("warning", "processing", "W", "Patient.name")
    assert (result.issues[warning], result.resources[warning]) == (2, 1)
    assert result.pass_rate == pytest.approx(2 / 3)


def test_below_threshold() -> None:
    good = TypeResult("Patient", sampled=100, passed=99)
    bad = TypeResult("Encounter", sampled=100, passed=98)
    empty = TypeResult("Procedure")
    assert below_threshold([good, bad, empty]) == [bad, empty]


# Calling HAPI ------------------------------------------------------------------------------


def _client(handler: Any) -> httpx.Client:
    return httpx.Client(base_url=BASE_URL, transport=httpx.MockTransport(handler))


@pytest.mark.parametrize("status", [200, 412, 422])
def test_validate_one_reads_the_outcome_at_any_validation_status(status: int) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, json=_outcome(*UNEXPANDABLE_LOINC))

    line = '{"resourceType":"DocumentReference","id":"d-1"}'
    outcome = validate_one(_client(handler), "DocumentReference", "d-1", line)
    assert outcome.terminology_unchecked
    assert requests[0].url.path == "/fhir/DocumentReference/$validate"
    assert requests[0].content == line.encode()
    assert requests[0].headers["Content-Type"] == "application/fhir+json"


def test_validate_one_retries_transient_errors() -> None:
    answers = iter([httpx.Response(503), httpx.Response(200, json=_outcome())])
    slept: list[float] = []
    outcome = validate_one(
        _client(lambda request: next(answers)), "Patient", "p-1", "{}", sleep=slept.append
    )
    assert not outcome.failed
    assert slept == [2.0]


@pytest.mark.parametrize(
    ("status", "body"),
    [(500, {"text": "boom"}), (503, {}), (200, {"json": {"resourceType": "Bundle"}})],
)
def test_validate_one_fails_on_other_answers(status: int, body: dict[str, Any]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, **body)

    with pytest.raises(RuntimeError, match=r"\$validate Patient/p-1"):
        validate_one(_client(handler), "Patient", "p-1", "{}", sleep=lambda seconds: None)


def test_validate_run_validates_the_sample_of_every_file(monkeypatch: pytest.MonkeyPatch) -> None:
    files = {
        "k/Patient/1": ["p-1", "p-2"],
        "k/Patient/2": ["p-3"],
        "k/DocumentReference/1": ["d-1"],
    }
    manifest = {
        "outputs": [
            {"type": key.split("/")[1], "key": key, "lines": len(ids)} for key, ids in files.items()
        ]
    }
    monkeypatch.setattr(validate, "read_manifest", lambda s3, source, run: manifest)
    monkeypatch.setattr(
        validate,
        "iter_lines",
        lambda s3, output: [
            json.dumps({"resourceType": output["type"], "id": i}) for i in files[output["key"]]
        ],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        resource = json.loads(request.content)
        if resource["id"] == "p-2":
            return httpx.Response(200, json=_outcome(_issue("error", "X", "Patient.name")))
        if resource["resourceType"] == "DocumentReference":
            return httpx.Response(200, json=_outcome(*UNEXPANDABLE_LOINC))
        return httpx.Response(200, json=_outcome())

    no_bucket: Any = None  # reads are patched above
    results = validate_run(_client(handler), no_bucket, "hospital_a", "RUN", rate=1.0, workers=2)
    assert list(results) == ["DocumentReference", "Patient"]
    patient = results["Patient"]
    assert (patient.exported_lines, patient.sampled, patient.passed) == (3, 3, 2)
    document = results["DocumentReference"]
    assert (document.sampled, document.passed, document.terminology_unchecked) == (1, 1, 1)


def test_main_records_then_fails_under_the_threshold(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    results = {
        "Patient": TypeResult("Patient", exported_lines=10, sampled=10, passed=10),
        "Encounter": TypeResult("Encounter", exported_lines=10, sampled=10, passed=9),
    }
    recorded: list[Any] = []
    monkeypatch.setattr(validate, "landing_client", lambda: None)
    monkeypatch.setattr(validate, "latest_run", lambda s3, source: "RUN")
    monkeypatch.setattr(validate, "read_manifest", lambda s3, source, run: {"outputs": []})
    monkeypatch.setattr(validate, "validate_manifest", lambda *args: results)
    monkeypatch.setattr(validate, "warehouse_dsn", lambda: "postgresql://unused")
    monkeypatch.setattr(validate, "record", lambda conn, *args: recorded.append(args))

    class FakeConn:
        def __enter__(self) -> "FakeConn":
            return self

        def __exit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr(psycopg, "connect", lambda dsn: FakeConn())
    assert validate.main(["--rate", "1"]) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out)["by_type"]["Encounter"]["pass_rate"] == 0.9
    assert "DQ-02" in captured.err
    assert recorded and recorded[0][0] == "hospital_a"
    assert recorded[0][-1] == "declared"


def test_main_validates_a_release_against_base_r4(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    calls: list[Any] = []
    recorded: list[Any] = []
    results = {"Patient": TypeResult("Patient", exported_lines=5, sampled=5, passed=5)}
    monkeypatch.setattr(validate, "landing_client", lambda: None)
    monkeypatch.setattr(validate, "release_manifest", lambda s3, release: {"release": release})

    def fake_validate(*args: Any) -> dict[str, TypeResult]:
        calls.append(args)
        return results

    monkeypatch.setattr(validate, "validate_manifest", fake_validate)
    monkeypatch.setattr(validate, "warehouse_dsn", lambda: "postgresql://unused")
    monkeypatch.setattr(validate, "record", lambda conn, *args: recorded.append(args))

    class FakeConn:
        def __enter__(self) -> "FakeConn":
            return self

        def __exit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr(psycopg, "connect", lambda dsn: FakeConn())
    assert validate.main(["--source", "mimic"]) == 0
    assert calls[0][2] == {"release": "2.1.0"}
    assert calls[0][-1] is True  # base_r4
    assert recorded[0][:2] == ("mimic", "2.1.0")
    assert recorded[0][-1] == "base_r4"
    assert json.loads(capsys.readouterr().out)["profiles"] == "base_r4"


def test_strip_profiles_keeps_everything_else() -> None:
    line = json.dumps(
        {
            "resourceType": "Patient",
            "id": "p-1",
            "meta": {"profile": ["http://mimic.mit.edu/fhir/mimic/StructureDefinition/x"], "v": 1},
            "gender": "female",
        }
    )
    assert json.loads(strip_profiles(line)) == {
        "resourceType": "Patient",
        "id": "p-1",
        "meta": {"v": 1},
        "gender": "female",
    }
    only_profile = json.dumps({"resourceType": "Patient", "id": "p", "meta": {"profile": ["x"]}})
    assert json.loads(strip_profiles(only_profile)) == {"resourceType": "Patient", "id": "p"}
    unprofiled = '{"resourceType":"Patient","id":"p"}'
    assert strip_profiles(unprofiled) == unprofiled


def test_every_type_gets_at_least_one_resource_validated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A type whose 1% sample is empty still has one resource checked: the one with the lowest
    sample point, the same on every run."""
    patients = [{"resourceType": "Patient", "id": f"p-{n}"} for n in range(5)]
    organization = {"resourceType": "Organization", "id": "o-1"}
    files = {"k/Patient": patients[:3], "k/Patient2": patients[3:], "k/Org": [organization]}
    monkeypatch.setattr(
        validate, "iter_lines", lambda s3, output: [json.dumps(r) for r in files[output["key"]]]
    )
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["id"])
        return httpx.Response(200, json=_outcome())

    manifest = {
        "outputs": [
            {"type": "Patient", "key": "k/Patient", "lines": None},
            {"type": "Patient", "key": "k/Patient2", "lines": None},
            {"type": "Organization", "key": "k/Org", "lines": None},
        ]
    }
    no_bucket: Any = None
    results = validate_manifest(_client(handler), no_bucket, manifest, rate=0.01, seed=7)
    lowest = min(patients, key=lambda r: validate.sample_point("Patient", r["id"], 7))["id"]
    assert sorted(sent) == sorted([lowest, "o-1"])
    assert (results["Patient"].exported_lines, results["Patient"].sampled) == (5, 1)
    assert (results["Organization"].sampled, results["Organization"].passed) == (1, 1)


def test_validate_manifest_sends_resources_without_profiles_for_base_r4(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource = {"resourceType": "Patient", "id": "p-1", "meta": {"profile": ["http://x/P"]}}
    monkeypatch.setattr(validate, "iter_lines", lambda s3, output: [json.dumps(resource)])
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=_outcome())

    manifest = {"outputs": [{"type": "Patient", "key": "k", "lines": None}]}
    no_bucket: Any = None
    results = validate_manifest(_client(handler), no_bucket, manifest, rate=1.0, base_r4=True)
    assert sent == [{"resourceType": "Patient", "id": "p-1"}]
    assert (results["Patient"].exported_lines, results["Patient"].passed) == (1, 1)


def test_main_refuses_a_rate_outside_zero_to_one() -> None:
    with pytest.raises(SystemExit):
        validate.main(["--rate", "0"])


# Integration: the ops tables (needs: make up) -----------------------------------------------


@pytest.fixture
def conn() -> Iterator[psycopg.Connection[TupleRow]]:
    with (
        psycopg.connect(warehouse_dsn()) as connection,
        connection.transaction(force_rollback=True),
    ):
        yield connection


@pytest.mark.integration
def test_record_replaces_the_run_results(conn: psycopg.Connection[TupleRow]) -> None:
    result = TypeResult("Patient", exported_lines=100)
    result.add(classify("Patient", "p-1", _outcome(*UNKNOWN_RACE_SYSTEM)))
    result.add(classify("Patient", "p-2", _outcome(_issue("error", "X", "Patient.name[0]"))))
    for _ in range(2):  # recording again replaces, rather than adds
        record(conn, "test_validate", "RUN", 0.05, 7, [result], "base_r4")

    row = conn.execute(
        "SELECT sampled, passed, terminology_unchecked, pass_rate, profiles"
        " FROM ops.fhir_validation WHERE source = 'test_validate' AND run_id = 'RUN'"
    ).fetchone()
    assert row == (2, 1, 1, 0.5, "base_r4")
    issues = conn.execute(
        "SELECT severity, message_id, path, resources, issues FROM ops.fhir_validation_issue"
        " WHERE source = 'test_validate' ORDER BY message_id"
    ).fetchall()
    assert issues == [
        ("error", "Terminology_PassThrough_TX_Message", RACE.replace("[0]", ""), 1, 1),
        ("error", "Terminology_TX_NoValid_12", RACE.replace("[0]", ""), 1, 1),
        ("error", "X", "Patient.name", 1, 1),
    ]
