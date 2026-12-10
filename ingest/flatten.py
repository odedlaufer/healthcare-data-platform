"""Flatten FHIR R4 resources into typed rows for the raw_phi.fhir_* tables (FR-ING3).

Each of the 8 exported resource types has a table spec: its typed key columns, as a Polars
schema, and a function that reads them from one resource. Every row also carries the source,
the resource id, ``meta.versionId`` and ``meta.lastUpdated`` (the upsert key of FR-ING5), the
run id and the full resource as given, which becomes jsonb.

Reading follows FHIR rather than one source's habits, so the same specs serve Synthea through
HAPI and the MIMIC-IV demo:

- References are resolved to the target's resource id (``Patient/123``, an absolute URL, a
  ``_history`` suffix or ``urn:uuid:``); a reference to the wrong resource type is rejected.
- Instants are normalised to UTC. A date alone means midnight UTC; a partial date (year, or
  year and month) gives NULL and stays only in the resource, rather than being imputed here.
- A coded element gives the system, code and display of its first coding.

A resource that cannot be flattened raises ``RejectedResourceError`` with a rule name, which
resource accounting (FR-ING4) turns into a quarantined row. A resource type without a spec
(``other_spec``) is kept whole in raw_phi.fhir_other_resource.
"""

import base64
import binascii
import io
import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import cache
from typing import Any

import polars as pl

Resource = dict[str, Any]
Row = dict[str, Any]

UTC_TIMESTAMP = pl.Datetime("us", "UTC")
COMMON_SCHEMA: dict[str, pl.DataType] = {
    "source": pl.String(),
    "resource_id": pl.String(),
    "version_id": pl.String(),
    "last_updated": UTC_TIMESTAMP,
    "run_id": pl.String(),
}
MRN_TYPE = "MR"
US_CORE = "http://hl7.org/fhir/us/core/StructureDefinition/"


class RejectedResourceError(ValueError):
    """A resource that cannot be flattened; ``rule`` names the reason."""

    def __init__(self, rule: str, detail: str) -> None:
        super().__init__(f"{rule}: {detail}")
        self.rule = rule
        self.detail = detail


# Element readers ---------------------------------------------------------------------------


def text(value: Any) -> str | None:
    """A string value, or None when it is absent or empty."""
    if value is None or value == "":
        return None
    return str(value)


def first(items: Any) -> dict[str, Any]:
    """The first element of a list of objects, or an empty object."""
    if isinstance(items, list) and items and isinstance(items[0], dict):
        return items[0]
    return {}


def preferred(items: Any, use: str) -> dict[str, Any]:
    """The element with the given ``use`` (official name, home address), else the first."""
    if not isinstance(items, list):
        return {}
    return next((item for item in items if item.get("use") == use), first(items))


def joined(values: Any, separator: str = " ") -> str | None:
    """List of strings joined, or None when there are none."""
    if not isinstance(values, list):
        return text(values)
    parts = [str(value) for value in values if value not in (None, "")]
    return separator.join(parts) or None


def coding(concept: Any) -> tuple[str | None, str | None, str | None]:
    """System, code and display of a CodeableConcept's first coding."""
    found = first(concept.get("coding")) if isinstance(concept, dict) else {}
    return text(found.get("system")), text(found.get("code")), text(found.get("display"))


def code(concept: Any) -> str | None:
    """The code of a CodeableConcept's first coding."""
    return coding(concept)[1]


def reference_id(reference: Any, expected: str) -> str | None:
    """The id a Reference points to, checked against the expected resource type. A missing or
    display-only reference gives None."""
    if not isinstance(reference, dict) or not reference.get("reference"):
        return None
    value = str(reference["reference"])
    if value.startswith("urn:uuid:"):
        return value.removeprefix("urn:uuid:") or None
    parts = value.split("/")
    if "_history" in parts:
        parts = parts[: parts.index("_history")]
    if len(parts) < 2 or parts[-2] != expected or not parts[-1] or "?" in value:
        raise RejectedResourceError(
            "reference_type", f"expected a {expected} reference, got {value}"
        )
    return parts[-1]


def instant(value: Any) -> datetime | None:
    """A FHIR date, dateTime or instant as a UTC datetime. A date alone is midnight UTC; a
    partial date gives None. A time without a zone is rejected, as FHIR requires one."""
    if value is None or value == "":
        return None
    raw = str(value)
    if len(raw) < 10:
        _check_partial_date(raw)
        return None
    try:
        if len(raw) == 10:
            day = date.fromisoformat(raw)
            return datetime(day.year, day.month, day.day, tzinfo=UTC)
        parsed = datetime.fromisoformat(raw)
    except ValueError as error:
        raise RejectedResourceError("datetime", f"not a FHIR dateTime: {raw!r}") from error
    if parsed.tzinfo is None:
        raise RejectedResourceError("datetime", f"time without a zone: {raw!r}")
    return parsed.astimezone(UTC)


def a_date(value: Any) -> date | None:
    """A FHIR date as a date; a partial date gives None."""
    if value is None or value == "":
        return None
    raw = str(value)
    if len(raw) < 10:
        _check_partial_date(raw)
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError as error:
        raise RejectedResourceError("date", f"not a FHIR date: {raw!r}") from error


def _check_partial_date(raw: str) -> None:
    year, _, month = raw.partition("-")
    valid_month = not month or (len(month) == 2 and month.isdigit() and 1 <= int(month) <= 12)
    if not (len(year) == 4 and year.isdigit() and valid_month):
        raise RejectedResourceError("datetime", f"not a FHIR date: {raw!r}")


def number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise RejectedResourceError("number", f"not a decimal: {value!r}")
    return float(value)


# Resource types ----------------------------------------------------------------------------


def _mrn(resource: Resource) -> str | None:
    for identifier in resource.get("identifier") or []:
        codes = (c.get("code") for c in (identifier.get("type") or {}).get("coding") or [])
        if MRN_TYPE in codes:
            return text(identifier.get("value"))
    return None


def _us_core_category(resource: Resource, name: str) -> str | None:
    """The ombCategory code of a US Core race or ethnicity extension."""
    for extension in resource.get("extension") or []:
        if extension.get("url") == US_CORE + name:
            for part in extension.get("extension") or []:
                if part.get("url") == "ombCategory":
                    return text((part.get("valueCoding") or {}).get("code"))
    return None


def patient(resource: Resource) -> Row:
    name = preferred(resource.get("name"), "official")
    address = preferred(resource.get("address"), "home")
    phones = [t for t in resource.get("telecom") or [] if t.get("system") == "phone"]
    deceased_at = instant(resource.get("deceasedDateTime"))
    return {
        "mrn": _mrn(resource),
        "family_name": text(name.get("family")),
        "given_names": joined(name.get("given")),
        "birth_date": a_date(resource.get("birthDate")),
        "gender": text(resource.get("gender")),
        "deceased": resource.get("deceasedBoolean") is True or "deceasedDateTime" in resource,
        "deceased_at": deceased_at,
        "address_line": joined(address.get("line"), ", "),
        "city": text(address.get("city")),
        "state": text(address.get("state")),
        "postal_code": text(address.get("postalCode")),
        "country": text(address.get("country")),
        "phone": text(preferred(phones, "home").get("value")),
        "race_code": _us_core_category(resource, "us-core-race"),
        "ethnicity_code": _us_core_category(resource, "us-core-ethnicity"),
    }


def encounter(resource: Resource) -> Row:
    type_system, type_code, type_display = coding(first(resource.get("type")))
    reason_system, reason_code, reason_display = coding(first(resource.get("reasonCode")))
    period = resource.get("period") or {}
    return {
        "patient_id": reference_id(resource.get("subject"), "Patient"),
        "status": text(resource.get("status")),
        "class_code": text((resource.get("class") or {}).get("code")),
        "type_system": type_system,
        "type_code": type_code,
        "type_display": type_display,
        "start_at": instant(period.get("start")),
        "end_at": instant(period.get("end")),
        "location_id": reference_id(first(resource.get("location")).get("location"), "Location"),
        "organization_id": reference_id(resource.get("serviceProvider"), "Organization"),
        "practitioner_id": reference_id(
            first(resource.get("participant")).get("individual"), "Practitioner"
        ),
        "reason_system": reason_system,
        "reason_code": reason_code,
        "reason_display": reason_display,
        "identifier_system": text(first(resource.get("identifier")).get("system")),
        "part_of_id": reference_id(resource.get("partOf"), "Encounter"),
    }


def condition(resource: Resource) -> Row:
    code_system, code_value, code_display = coding(resource.get("code"))
    return {
        "patient_id": reference_id(resource.get("subject"), "Patient"),
        "encounter_id": reference_id(resource.get("encounter"), "Encounter"),
        "clinical_status": code(resource.get("clinicalStatus")),
        "verification_status": code(resource.get("verificationStatus")),
        "category_code": code(first(resource.get("category"))),
        "code_system": code_system,
        "code": code_value,
        "code_display": code_display,
        "onset_at": instant(
            resource.get("onsetDateTime") or (resource.get("onsetPeriod") or {}).get("start")
        ),
        "abatement_at": instant(
            resource.get("abatementDateTime")
            or (resource.get("abatementPeriod") or {}).get("start")
        ),
        "recorded_at": instant(resource.get("recordedDate")),
    }


def observation(resource: Resource) -> Row:
    code_system, code_value, code_display = coding(resource.get("code"))
    value_system, value_code, value_display = coding(resource.get("valueCodeableConcept"))
    quantity = resource.get("valueQuantity") or {}
    effective = (
        resource.get("effectiveDateTime")
        or resource.get("effectiveInstant")
        or (resource.get("effectivePeriod") or {}).get("start")
    )
    return {
        "patient_id": reference_id(resource.get("subject"), "Patient"),
        "encounter_id": reference_id(resource.get("encounter"), "Encounter"),
        "status": text(resource.get("status")),
        "category_code": code(first(resource.get("category"))),
        "code_system": code_system,
        "code": code_value,
        "code_display": code_display,
        "effective_at": instant(effective),
        "value_number": number(quantity.get("value")),
        "value_unit": text(quantity.get("unit")),
        "value_unit_code": text(quantity.get("code")),
        "value_code_system": value_system,
        "value_code": value_code,
        "value_code_display": value_display,
        "value_text": text(resource.get("valueString")),
    }


def medication_request(resource: Resource) -> Row:
    system, code_value, display = coding(resource.get("medicationCodeableConcept"))
    return {
        "patient_id": reference_id(resource.get("subject"), "Patient"),
        "encounter_id": reference_id(resource.get("encounter"), "Encounter"),
        "status": text(resource.get("status")),
        "intent": text(resource.get("intent")),
        "medication_system": system,
        "medication_code": code_value,
        "medication_display": display,
        "medication_id": reference_id(resource.get("medicationReference"), "Medication"),
        "authored_at": instant(resource.get("authoredOn")),
        "requester_id": reference_id(resource.get("requester"), "Practitioner"),
    }


def procedure(resource: Resource) -> Row:
    code_system, code_value, code_display = coding(resource.get("code"))
    period = resource.get("performedPeriod") or {}
    return {
        "patient_id": reference_id(resource.get("subject"), "Patient"),
        "encounter_id": reference_id(resource.get("encounter"), "Encounter"),
        "status": text(resource.get("status")),
        "code_system": code_system,
        "code": code_value,
        "code_display": code_display,
        "performed_start": instant(resource.get("performedDateTime") or period.get("start")),
        "performed_end": instant(period.get("end")),
    }


def immunization(resource: Resource) -> Row:
    system, code_value, display = coding(resource.get("vaccineCode"))
    return {
        "patient_id": reference_id(resource.get("patient"), "Patient"),
        "encounter_id": reference_id(resource.get("encounter"), "Encounter"),
        "status": text(resource.get("status")),
        "vaccine_system": system,
        "vaccine_code": code_value,
        "vaccine_display": display,
        "occurrence_at": instant(resource.get("occurrenceDateTime")),
    }


def _note_text(attachment: dict[str, Any]) -> str | None:
    """The attachment's inline data decoded as UTF-8 when it is text, else None."""
    content_type = str(attachment.get("contentType") or "")
    data = attachment.get("data")
    if not data or not content_type.startswith("text/"):
        return None
    try:
        return base64.b64decode(str(data), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError) as error:
        raise RejectedResourceError("attachment", "inline text is not base64 UTF-8") from error


def document_reference(resource: Resource) -> Row:
    type_system, type_code, type_display = coding(resource.get("type"))
    attachment = first(resource.get("content")).get("attachment") or {}
    context = resource.get("context") or {}
    return {
        "patient_id": reference_id(resource.get("subject"), "Patient"),
        "encounter_id": reference_id(first(context.get("encounter")), "Encounter"),
        "status": text(resource.get("status")),
        "type_system": type_system,
        "type_code": type_code,
        "type_display": type_display,
        "document_at": instant(resource.get("date")),
        "content_type": text(attachment.get("contentType")),
        "note_text": _note_text(attachment),
    }


# Table specs -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TableSpec:
    resource_type: str
    table: str
    columns: dict[str, pl.DataType]
    flatten: Callable[[Resource], Row]

    @property
    def schema(self) -> dict[str, pl.DataType]:
        """Every column copied into the table, in order."""
        return {**COMMON_SCHEMA, **self.columns, "resource": pl.String()}


def _strings(*names: str) -> dict[str, pl.DataType]:
    return {name: pl.String() for name in names}


def _timestamps(*names: str) -> dict[str, pl.DataType]:
    return dict.fromkeys(names, UTC_TIMESTAMP)


SPECS: dict[str, TableSpec] = {
    spec.resource_type: spec
    for spec in (
        TableSpec(
            "Patient",
            "raw_phi.fhir_patient",
            {
                **_strings("mrn", "family_name", "given_names"),
                "birth_date": pl.Date(),
                "gender": pl.String(),
                "deceased": pl.Boolean(),
                "deceased_at": UTC_TIMESTAMP,
                **_strings(
                    "address_line",
                    "city",
                    "state",
                    "postal_code",
                    "country",
                    "phone",
                    "race_code",
                    "ethnicity_code",
                ),
            },
            patient,
        ),
        TableSpec(
            "Encounter",
            "raw_phi.fhir_encounter",
            {
                **_strings(
                    "patient_id", "status", "class_code", "type_system", "type_code", "type_display"
                ),
                **_timestamps("start_at", "end_at"),
                **_strings(
                    "location_id",
                    "organization_id",
                    "practitioner_id",
                    "reason_system",
                    "reason_code",
                    "reason_display",
                    "identifier_system",
                    "part_of_id",
                ),
            },
            encounter,
        ),
        TableSpec(
            "Condition",
            "raw_phi.fhir_condition",
            {
                **_strings(
                    "patient_id",
                    "encounter_id",
                    "clinical_status",
                    "verification_status",
                    "category_code",
                    "code_system",
                    "code",
                    "code_display",
                ),
                **_timestamps("onset_at", "abatement_at", "recorded_at"),
            },
            condition,
        ),
        TableSpec(
            "Observation",
            "raw_phi.fhir_observation",
            {
                **_strings(
                    "patient_id",
                    "encounter_id",
                    "status",
                    "category_code",
                    "code_system",
                    "code",
                    "code_display",
                ),
                "effective_at": UTC_TIMESTAMP,
                "value_number": pl.Float64(),
                **_strings(
                    "value_unit",
                    "value_unit_code",
                    "value_code_system",
                    "value_code",
                    "value_code_display",
                    "value_text",
                ),
            },
            observation,
        ),
        TableSpec(
            "MedicationRequest",
            "raw_phi.fhir_medication_request",
            {
                **_strings(
                    "patient_id",
                    "encounter_id",
                    "status",
                    "intent",
                    "medication_system",
                    "medication_code",
                    "medication_display",
                    "medication_id",
                ),
                "authored_at": UTC_TIMESTAMP,
                "requester_id": pl.String(),
            },
            medication_request,
        ),
        TableSpec(
            "Procedure",
            "raw_phi.fhir_procedure",
            {
                **_strings(
                    "patient_id", "encounter_id", "status", "code_system", "code", "code_display"
                ),
                **_timestamps("performed_start", "performed_end"),
            },
            procedure,
        ),
        TableSpec(
            "Immunization",
            "raw_phi.fhir_immunization",
            {
                **_strings(
                    "patient_id",
                    "encounter_id",
                    "status",
                    "vaccine_system",
                    "vaccine_code",
                    "vaccine_display",
                ),
                "occurrence_at": UTC_TIMESTAMP,
            },
            immunization,
        ),
        TableSpec(
            "DocumentReference",
            "raw_phi.fhir_document_reference",
            {
                **_strings(
                    "patient_id",
                    "encounter_id",
                    "status",
                    "type_system",
                    "type_code",
                    "type_display",
                ),
                "document_at": UTC_TIMESTAMP,
                **_strings("content_type", "note_text"),
            },
            document_reference,
        ),
    )
}


OTHER_TABLE = "raw_phi.fhir_other_resource"


def _patient_of(resource: Resource) -> str | None:
    """The patient a resource of any type is about, when ``subject`` or ``patient`` points to a
    Patient; a subject of another type (a Group, a Location) gives None."""
    for element in ("subject", "patient"):
        reference = resource.get(element)
        if isinstance(reference, dict) and "Patient/" in str(reference.get("reference", "")):
            return reference_id(reference, "Patient")
    return None


def other_resource(resource: Resource) -> Row:
    return {
        "resource_type": text(resource.get("resourceType")),
        "patient_id": _patient_of(resource),
    }


@cache
def other_spec(resource_type: str) -> TableSpec:
    """A resource type without typed columns (in MIMIC: Medication, MedicationAdministration,
    MedicationDispense, MedicationStatement, Location, Organization, Specimen). It is kept whole
    in raw_phi.fhir_other_resource, with its patient, so resource accounting stays exact; the
    CDM models decide which types need typed columns (Phase 4)."""
    return TableSpec(
        resource_type,
        OTHER_TABLE,
        {"resource_type": pl.String(), "patient_id": pl.String()},
        other_resource,
    )


def spec_for(resource_type: str) -> TableSpec:
    """The typed spec of a resource type, or the catch-all one."""
    return SPECS.get(resource_type) or other_spec(resource_type)


# Rows and frames ---------------------------------------------------------------------------


def flatten_line(spec: TableSpec, line: str, source: str, run_id: str) -> Row:
    """One NDJSON line of ``spec``'s resource type as a full table row."""
    if "\\u0000" in line:
        raise RejectedResourceError("json", "contains \\u0000, which jsonb cannot store")
    try:
        resource = json.loads(line)
    except json.JSONDecodeError as error:
        raise RejectedResourceError("json", f"not JSON: {error.msg}") from error
    if not isinstance(resource, dict):
        raise RejectedResourceError("json", "not a JSON object")
    if resource.get("resourceType") != spec.resource_type:
        found = resource.get("resourceType")
        raise RejectedResourceError("resource_type", f"expected {spec.resource_type}, got {found}")
    resource_id = text(resource.get("id"))
    if resource_id is None:
        raise RejectedResourceError("missing_id", "resource has no id")
    meta = resource.get("meta") or {}
    return {
        "source": source,
        "resource_id": resource_id,
        "version_id": text(meta.get("versionId")),
        "last_updated": instant(meta.get("lastUpdated")),
        "run_id": run_id,
        **spec.flatten(resource),
        "resource": line,
    }


def to_frame(spec: TableSpec, rows: Sequence[Row]) -> pl.DataFrame:
    """Rows as a frame with the table's exact schema; a value of the wrong type fails."""
    schema = spec.schema
    columns = {name: [row[name] for row in rows] for name in schema}
    return pl.DataFrame(columns, schema=schema, strict=True)


def to_copy_csv(frame: pl.DataFrame) -> bytes:
    """The frame as headerless CSV for COPY. Timestamps are written as naive UTC, so the
    loading session must use the UTC time zone; NULL is an empty unquoted field."""
    timestamps = [name for name, dtype in frame.schema.items() if isinstance(dtype, pl.Datetime)]
    naive = frame.with_columns(pl.col(name).dt.replace_time_zone(None) for name in timestamps)
    buffer = io.BytesIO()
    naive.write_csv(buffer, include_header=False, null_value="")
    return buffer.getvalue()


def flatten_lines(spec: TableSpec, lines: Iterable[str], source: str, run_id: str) -> pl.DataFrame:
    """Flatten NDJSON lines of one resource type into a typed frame."""
    return to_frame(spec, [flatten_line(spec, line, source, run_id) for line in lines])
