"""FR-ING3: each exported resource type flattens into typed key columns plus the resource."""

import base64
import csv
import io
import json
from datetime import UTC, date, datetime
from typing import Any

import polars as pl
import pytest

from ingest.flatten import (
    SPECS,
    RejectedResourceError,
    a_date,
    flatten_line,
    flatten_lines,
    instant,
    other_spec,
    reference_id,
    spec_for,
    to_copy_csv,
    to_frame,
)

SOURCE = "hospital_a"
RUN = "20261201T074301Z"
META = {"versionId": "3", "lastUpdated": "2026-11-30T12:34:56.789+00:00"}
NOTE = "\n2019-05-02\n\n# Chief Complaint\nCough.\n"


def _line(resource: dict[str, Any]) -> str:
    return json.dumps(resource, separators=(",", ":"))


def _flatten(resource: dict[str, Any]) -> dict[str, Any]:
    return flatten_line(SPECS[resource["resourceType"]], _line(resource), SOURCE, RUN)


def _cc(system: str, code: str, display: str) -> dict[str, Any]:
    return {"coding": [{"system": system, "code": code, "display": display}], "text": display}


SNOMED = "http://snomed.info/sct"
LOINC = "http://loinc.org"

PATIENT: dict[str, Any] = {
    "resourceType": "Patient",
    "id": "p-1",
    "meta": META,
    "extension": [
        {
            "url": "http://hl7.org/fhir/us/core/StructureDefinition/us-core-race",
            "extension": [
                {
                    "url": "ombCategory",
                    "valueCoding": {"system": "urn:oid:2.16.840.1.113883.6.238", "code": "2106-3"},
                },
                {"url": "text", "valueString": "White"},
            ],
        },
        {
            "url": "http://hl7.org/fhir/us/core/StructureDefinition/us-core-ethnicity",
            "extension": [
                {
                    "url": "ombCategory",
                    "valueCoding": {"system": "urn:oid:2.16.840.1.113883.6.238", "code": "2186-5"},
                }
            ],
        },
    ],
    "identifier": [
        {"system": "https://github.com/synthetichealth/synthea", "value": "p-1"},
        {
            "type": {
                "coding": [
                    {"system": "http://terminology.hl7.org/CodeSystem/v2-0203", "code": "MR"}
                ]
            },
            "system": "http://hospital.smarthealthit.org",
            "value": "mrn-123",
        },
        {
            "type": {
                "coding": [
                    {"system": "http://terminology.hl7.org/CodeSystem/v2-0203", "code": "SS"}
                ]
            },
            "value": "999-12-3456",
        },
    ],
    "name": [
        {"use": "maiden", "family": "Old", "given": ["Ann"]},
        {"use": "official", "family": "Smith", "given": ["Ann", "Marie"], "prefix": ["Mrs."]},
    ],
    "telecom": [
        {"system": "email", "value": "ann@example.org"},
        {"system": "phone", "value": "555-111-2222", "use": "work"},
        {"system": "phone", "value": "555-333-4444", "use": "home"},
    ],
    "gender": "female",
    "birthDate": "1970-03-04",
    "deceasedDateTime": "2020-01-02T03:04:05-05:00",
    "address": [
        {
            "line": ["1 Main St", "Apt 2"],
            "city": "Boston",
            "state": "MA",
            "postalCode": "02118",
            "country": "US",
        }
    ],
}


def test_patient() -> None:
    row = _flatten(PATIENT)
    assert row == {
        "source": SOURCE,
        "resource_id": "p-1",
        "version_id": "3",
        "last_updated": datetime(2026, 11, 30, 12, 34, 56, 789000, tzinfo=UTC),
        "run_id": RUN,
        "mrn": "mrn-123",
        "family_name": "Smith",
        "given_names": "Ann Marie",
        "birth_date": date(1970, 3, 4),
        "gender": "female",
        "deceased": True,
        "deceased_at": datetime(2020, 1, 2, 8, 4, 5, tzinfo=UTC),
        "address_line": "1 Main St, Apt 2",
        "city": "Boston",
        "state": "MA",
        "postal_code": "02118",
        "country": "US",
        "phone": "555-333-4444",
        "race_code": "2106-3",
        "ethnicity_code": "2186-5",
        "resource": _line(PATIENT),
    }


def test_patient_with_only_the_required_elements() -> None:
    row = _flatten({"resourceType": "Patient", "id": "p-2"})
    assert row["version_id"] is None
    assert row["last_updated"] is None
    assert row["deceased"] is False
    assert all(
        row[column] is None
        for column in SPECS["Patient"].columns
        if column != "deceased"  # never NULL
    )


def test_encounter() -> None:
    resource = {
        "resourceType": "Encounter",
        "id": "e-1",
        "meta": META,
        "status": "finished",
        "class": {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "code": "IMP"},
        "type": [_cc(SNOMED, "185347001", "Encounter for problem")],
        "subject": {"reference": "Patient/p-1", "display": "Mrs. Ann Smith"},
        "participant": [{"individual": {"reference": "Practitioner/dr-1"}}],
        "period": {"start": "2019-05-02T10:00:00+02:00", "end": "2019-05-02T11:30:00+02:00"},
        "reasonCode": [_cc(SNOMED, "10509002", "Acute bronchitis")],
        "location": [{"location": {"reference": "Location/loc-1"}}],
        "serviceProvider": {"reference": "Organization/org-1"},
        "identifier": [{"system": "http://example.org/identifier/encounter-icu", "value": "77"}],
        "partOf": {"reference": "Encounter/e-0"},
    }
    row = _flatten(resource)
    assert {k: v for k, v in row.items() if k in SPECS["Encounter"].columns} == {
        "patient_id": "p-1",
        "status": "finished",
        "class_code": "IMP",
        "type_system": SNOMED,
        "type_code": "185347001",
        "type_display": "Encounter for problem",
        "start_at": datetime(2019, 5, 2, 8, 0, tzinfo=UTC),
        "end_at": datetime(2019, 5, 2, 9, 30, tzinfo=UTC),
        "location_id": "loc-1",
        "organization_id": "org-1",
        "practitioner_id": "dr-1",
        "reason_system": SNOMED,
        "reason_code": "10509002",
        "reason_display": "Acute bronchitis",
        "identifier_system": "http://example.org/identifier/encounter-icu",
        "part_of_id": "e-0",
    }


def test_condition() -> None:
    resource = {
        "resourceType": "Condition",
        "id": "c-1",
        "clinicalStatus": _cc(
            "http://terminology.hl7.org/CodeSystem/condition-clinical", "resolved", "Resolved"
        ),
        "verificationStatus": _cc(
            "http://terminology.hl7.org/CodeSystem/condition-ver-status", "confirmed", "Confirmed"
        ),
        "category": [_cc("http://terminology.hl7.org/CodeSystem/condition-category", "x", "X")],
        "code": _cc(SNOMED, "10509002", "Acute bronchitis"),
        "subject": {"reference": "Patient/p-1"},
        "encounter": {"reference": "Encounter/e-1"},
        "onsetDateTime": "2019-05-02T10:00:00+00:00",
        "abatementDateTime": "2019-05-20T10:00:00+00:00",
        "recordedDate": "2019-05-02T10:00:00+00:00",
    }
    row = _flatten(resource)
    assert row["patient_id"] == "p-1"
    assert row["encounter_id"] == "e-1"
    assert row["clinical_status"] == "resolved"
    assert row["verification_status"] == "confirmed"
    assert row["category_code"] == "x"
    assert (row["code_system"], row["code"]) == (SNOMED, "10509002")
    assert row["onset_at"] == datetime(2019, 5, 2, 10, tzinfo=UTC)
    assert row["abatement_at"] == datetime(2019, 5, 20, 10, tzinfo=UTC)
    assert row["recorded_at"] == datetime(2019, 5, 2, 10, tzinfo=UTC)


def test_observation_with_a_quantity() -> None:
    resource = {
        "resourceType": "Observation",
        "id": "o-1",
        "status": "final",
        "category": [
            _cc(
                "http://terminology.hl7.org/CodeSystem/observation-category",
                "laboratory",
                "Laboratory",
            )
        ],
        "code": _cc(LOINC, "4548-4", "Hemoglobin A1c"),
        "subject": {"reference": "Patient/p-1"},
        "encounter": {"reference": "Encounter/e-1"},
        "effectiveDateTime": "2019-05-02T10:00:00+00:00",
        "valueQuantity": {
            "value": 6,
            "unit": "%",
            "system": "http://unitsofmeasure.org",
            "code": "%",
        },
    }
    row = _flatten(resource)
    assert row["category_code"] == "laboratory"
    assert (row["code_system"], row["code"], row["code_display"]) == (
        LOINC,
        "4548-4",
        "Hemoglobin A1c",
    )
    assert row["effective_at"] == datetime(2019, 5, 2, 10, tzinfo=UTC)
    assert row["value_number"] == 6.0
    assert isinstance(row["value_number"], float)
    assert (row["value_unit"], row["value_unit_code"]) == ("%", "%")
    assert row["value_code"] is None
    assert row["value_text"] is None


def test_observation_with_a_coded_value_and_a_period() -> None:
    resource = {
        "resourceType": "Observation",
        "id": "o-2",
        "status": "final",
        "code": _cc(LOINC, "72166-2", "Tobacco smoking status"),
        "subject": {"reference": "Patient/p-1"},
        "effectivePeriod": {"start": "2019-05-02", "end": "2019-05-03"},
        "valueCodeableConcept": _cc(SNOMED, "266919005", "Never smoked tobacco"),
    }
    row = _flatten(resource)
    assert row["effective_at"] == datetime(2019, 5, 2, tzinfo=UTC)
    assert (row["value_code_system"], row["value_code"], row["value_code_display"]) == (
        SNOMED,
        "266919005",
        "Never smoked tobacco",
    )
    assert row["value_number"] is None
    assert row["encounter_id"] is None


def test_observation_components_stay_in_the_resource() -> None:
    resource = {
        "resourceType": "Observation",
        "id": "o-3",
        "status": "final",
        "code": _cc(LOINC, "85354-9", "Blood pressure panel"),
        "subject": {"reference": "Patient/p-1"},
        "effectiveDateTime": "2019-05-02T10:00:00+00:00",
        "component": [
            {"code": _cc(LOINC, "8480-6", "Systolic"), "valueQuantity": {"value": 120.5}},
        ],
    }
    row = _flatten(resource)
    assert row["value_number"] is None
    assert json.loads(row["resource"])["component"][0]["valueQuantity"]["value"] == 120.5


def test_observation_with_a_string_quantity_is_rejected() -> None:
    resource = {
        "resourceType": "Observation",
        "id": "o-4",
        "code": _cc(LOINC, "1-1", "x"),
        "valueQuantity": {"value": "6.1"},
    }
    with pytest.raises(RejectedResourceError) as raised:
        _flatten(resource)
    assert raised.value.rule == "number"


def test_medication_request_by_code_and_by_reference() -> None:
    by_code = {
        "resourceType": "MedicationRequest",
        "id": "m-1",
        "status": "stopped",
        "intent": "order",
        "medicationCodeableConcept": _cc(
            "http://www.nlm.nih.gov/research/umls/rxnorm", "313782", "Acetaminophen 325 MG"
        ),
        "subject": {"reference": "Patient/p-1"},
        "encounter": {"reference": "Encounter/e-1"},
        "authoredOn": "2019-05-02T10:00:00+00:00",
        "requester": {"reference": "Practitioner/dr-1"},
    }
    row = _flatten(by_code)
    assert (row["medication_code"], row["medication_id"]) == ("313782", None)
    assert (row["status"], row["intent"], row["requester_id"]) == ("stopped", "order", "dr-1")
    assert row["authored_at"] == datetime(2019, 5, 2, 10, tzinfo=UTC)

    by_reference = {
        "resourceType": "MedicationRequest",
        "id": "m-2",
        "medicationReference": {"reference": "Medication/med-9"},
        "subject": {"reference": "Patient/p-1"},
    }
    row = _flatten(by_reference)
    assert (row["medication_code"], row["medication_id"]) == (None, "med-9")


def test_procedure_with_a_period() -> None:
    resource = {
        "resourceType": "Procedure",
        "id": "pr-1",
        "status": "completed",
        "code": _cc(SNOMED, "430193006", "Medication reconciliation"),
        "subject": {"reference": "Patient/p-1"},
        "encounter": {"reference": "Encounter/e-1"},
        "performedPeriod": {
            "start": "2019-05-02T10:00:00+00:00",
            "end": "2019-05-02T10:15:00+00:00",
        },
    }
    row = _flatten(resource)
    assert row["code"] == "430193006"
    assert row["performed_start"] == datetime(2019, 5, 2, 10, tzinfo=UTC)
    assert row["performed_end"] == datetime(2019, 5, 2, 10, 15, tzinfo=UTC)


def test_procedure_with_a_date_time() -> None:
    resource = {
        "resourceType": "Procedure",
        "id": "pr-2",
        "subject": {"reference": "Patient/p-1"},
        "performedDateTime": "2019-05-02T10:00:00Z",
    }
    row = _flatten(resource)
    assert row["performed_start"] == datetime(2019, 5, 2, 10, tzinfo=UTC)
    assert row["performed_end"] is None


def test_immunization_uses_patient_not_subject() -> None:
    resource = {
        "resourceType": "Immunization",
        "id": "i-1",
        "status": "completed",
        "vaccineCode": _cc("http://hl7.org/fhir/sid/cvx", "140", "Influenza, seasonal"),
        "patient": {"reference": "Patient/p-1"},
        "encounter": {"reference": "Encounter/e-1"},
        "occurrenceDateTime": "2019-05-02T10:00:00+00:00",
    }
    row = _flatten(resource)
    assert row["patient_id"] == "p-1"
    assert (row["vaccine_system"], row["vaccine_code"]) == ("http://hl7.org/fhir/sid/cvx", "140")
    assert row["occurrence_at"] == datetime(2019, 5, 2, 10, tzinfo=UTC)


def _document(attachment: dict[str, Any]) -> dict[str, Any]:
    return {
        "resourceType": "DocumentReference",
        "id": "d-1",
        "status": "superseded",
        "type": _cc(LOINC, "34117-2", "History and physical note"),
        "subject": {"reference": "Patient/p-1"},
        "date": "2019-05-02T10:00:00.000+00:00",
        "content": [{"attachment": attachment}],
        "context": {"encounter": [{"reference": "Encounter/e-1"}]},
    }


def test_document_reference_decodes_its_note() -> None:
    attachment = {
        "contentType": "text/plain; charset=utf-8",
        "data": base64.b64encode(NOTE.encode()).decode(),
    }
    row = _flatten(_document(attachment))
    assert row["encounter_id"] == "e-1"
    assert row["type_code"] == "34117-2"
    assert row["document_at"] == datetime(2019, 5, 2, 10, tzinfo=UTC)
    assert row["content_type"] == "text/plain; charset=utf-8"
    assert row["note_text"] == NOTE


def test_document_reference_keeps_no_text_for_binary_content() -> None:
    attachment = {"contentType": "application/pdf", "data": base64.b64encode(b"%PDF").decode()}
    assert _flatten(_document(attachment))["note_text"] is None


def test_document_reference_with_broken_base64_is_rejected() -> None:
    with pytest.raises(RejectedResourceError) as raised:
        _flatten(_document({"contentType": "text/plain", "data": "not base64!"}))
    assert raised.value.rule == "attachment"


@pytest.mark.parametrize(
    ("reference", "expected"),
    [
        ({"reference": "Patient/p-1"}, "p-1"),
        ({"reference": "Patient/p-1/_history/4"}, "p-1"),
        ({"reference": "http://hapi.test/fhir/Patient/p-1"}, "p-1"),
        ({"reference": "urn:uuid:3c2b5a6e"}, "3c2b5a6e"),
        ({"display": "Display only"}, None),
        (None, None),
    ],
)
def test_reference_id(reference: Any, expected: str | None) -> None:
    assert reference_id(reference, "Patient") == expected


@pytest.mark.parametrize(
    "reference",
    ["Group/g-1", "Patient", "Patient?identifier=http://x|1", "Patient/"],
)
def test_reference_id_rejects_other_targets(reference: str) -> None:
    with pytest.raises(RejectedResourceError) as raised:
        reference_id({"reference": reference}, "Patient")
    assert raised.value.rule == "reference_type"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2019-05-02T10:00:00Z", datetime(2019, 5, 2, 10, tzinfo=UTC)),
        ("2019-05-02T10:00:00.123-04:00", datetime(2019, 5, 2, 14, 0, 0, 123000, tzinfo=UTC)),
        ("2019-05-02", datetime(2019, 5, 2, tzinfo=UTC)),
        ("2019-05", None),
        ("2019", None),
        ("", None),
        (None, None),
    ],
)
def test_instant(value: str | None, expected: datetime | None) -> None:
    assert instant(value) == expected


@pytest.mark.parametrize("value", ["2019-05-02T10:00:00", "yesterday", "2019-13", "2019-02-30"])
def test_instant_rejects_invalid_values(value: str) -> None:
    with pytest.raises(RejectedResourceError) as raised:
        instant(value)
    assert raised.value.rule == "datetime"


def test_a_date() -> None:
    assert a_date("1970-03-04") == date(1970, 3, 4)
    assert a_date("1970") is None
    with pytest.raises(RejectedResourceError):
        a_date("1970-02-30")


@pytest.mark.parametrize(
    ("line", "rule"),
    [
        ("{not json", "json"),
        ("[1, 2]", "json"),
        ('{"resourceType": "Observation", "id": "o-1"}', "resource_type"),
        ('{"resourceType": "Patient"}', "missing_id"),
        ('{"resourceType": "Patient", "id": ""}', "missing_id"),
        ("", "json"),
    ],
)
def test_flatten_line_rejects(line: str, rule: str) -> None:
    with pytest.raises(RejectedResourceError) as raised:
        flatten_line(SPECS["Patient"], line, SOURCE, RUN)
    assert raised.value.rule == rule


def test_every_exported_type_has_a_spec() -> None:
    from ingest.bulk_export import EXPORT_TYPES

    assert set(SPECS) == set(EXPORT_TYPES)
    assert len({spec.table for spec in SPECS.values()}) == len(SPECS)


@pytest.mark.parametrize("resource_type", sorted(SPECS))
def test_every_flattener_fills_exactly_its_columns(resource_type: str) -> None:
    spec = SPECS[resource_type]
    row = flatten_line(spec, _line({"resourceType": resource_type, "id": "x"}), SOURCE, RUN)
    assert list(row) == list(spec.schema)
    frame = to_frame(spec, [row])
    assert frame.schema == pl.Schema(spec.schema)


def test_frames_are_strictly_typed() -> None:
    spec = SPECS["Observation"]
    row = _flatten({"resourceType": "Observation", "id": "o-1"})
    row["value_number"] = "six"
    with pytest.raises((TypeError, pl.exceptions.PolarsError)):
        to_frame(spec, [row])


def test_copy_csv_writes_naive_utc_and_empty_nulls() -> None:
    frame = flatten_lines(SPECS["Patient"], [_line(PATIENT)], SOURCE, RUN)
    rows = list(csv.reader(io.StringIO(to_copy_csv(frame).decode())))
    assert len(rows) == 1
    fields = dict(zip(SPECS["Patient"].schema, rows[0], strict=True))
    assert fields["deceased_at"].startswith("2020-01-02T08:04:05")
    assert "+" not in fields["deceased_at"]
    assert fields["birth_date"] == "1970-03-04"
    assert fields["deceased"] == "true"
    assert json.loads(fields["resource"]) == PATIENT


def test_copy_csv_quotes_text_with_commas_quotes_and_newlines() -> None:
    attachment = {
        "contentType": "text/plain",
        "data": base64.b64encode(b'He said "hi",\nthen left.').decode(),
    }
    frame = flatten_lines(SPECS["DocumentReference"], [_line(_document(attachment))], SOURCE, RUN)
    payload = to_copy_csv(frame).decode()
    rows = list(csv.reader(io.StringIO(payload)))
    fields = dict(zip(SPECS["DocumentReference"].schema, rows[0], strict=True))
    assert fields["note_text"] == 'He said "hi",\nthen left.'
    assert fields["encounter_id"] == "e-1"
    assert "d-1,,," in payload  # NULL version_id and last_updated: empty, unquoted


def test_spec_for_falls_back_to_the_catch_all_table() -> None:
    assert spec_for("Patient") is SPECS["Patient"]
    other = spec_for("MedicationAdministration")
    assert other is other_spec("MedicationAdministration")
    assert other.table == "raw_phi.fhir_other_resource"
    assert list(other.schema) == [
        "source",
        "resource_id",
        "version_id",
        "last_updated",
        "run_id",
        "resource_type",
        "patient_id",
        "resource",
    ]


@pytest.mark.parametrize(
    ("resource", "patient_id"),
    [
        ({"subject": {"reference": "Patient/p-1"}}, "p-1"),
        ({"patient": {"reference": "Patient/p-2"}}, "p-2"),
        ({"subject": {"reference": "Group/g-1"}}, None),
        ({"subject": {"display": "someone"}}, None),
        ({}, None),
    ],
)
def test_other_types_keep_their_patient(resource: dict[str, Any], patient_id: str | None) -> None:
    line = json.dumps({"resourceType": "MedicationAdministration", "id": "m-1", **resource})
    row = flatten_line(spec_for("MedicationAdministration"), line, SOURCE, RUN)
    assert (row["resource_type"], row["patient_id"]) == ("MedicationAdministration", patient_id)
