"""PII and PHI tags on every catalogued column, for the steward to review (GOV-8, ADR-016).

Every column of every table and view in the warehouse gets one PII tag, and a column that can
identify a person also gets one PHI tag:

- PII.Sensitive: any column of a person-level table (one with a person or patient key, or a
  column that identifies directly); health data about a person is sensitive however it is
  keyed. PII.NonSensitive: every other column (aggregates, vocabularies, run histories).
- PHI.Direct: names, contact details, full birth dates, source record numbers, free text and
  the raw resources and messages, in the zones that hold them as received (raw_phi, mpi,
  truth, and census, which keeps the ADT feed's visit numbers and held HL7 messages).
- PHI.Quasi: what identifies in combination: dates of care, demographics, places, the
  platform's pseudonymous keys; and anything shaped like a direct identifier outside the
  identified zones (a scrubbed note, a 3-digit ZIP).

The catalog's login reads no rows (ADR-016), so OpenMetadata's sampling classifier cannot run;
the rules below read column names in the context of their zone, which the platform designs
and knows. They are applied as automated suggestions (labelType Automated, state Suggested).
The steward reviews them in OpenMetadata: a PII or PHI tag the steward has confirmed or set
by hand is never changed by a later run, so a review survives every sync.

Usage (normally through `make catalog-sync`):
    uv run python -m catalog.classify
"""

import json
import re
import sys
from collections import Counter
from collections.abc import Iterator
from typing import Any

import httpx

from catalog import provision
from catalog.ingest import DATABASE, SERVICE
from hdp_env import secret

PHI = "PHI"
OWNED = ("PII.", "PHI.")
# The zones that hold identifiers as received: the census keeps the ADT feed's visit numbers
# and, for held and reviewed events, the HL7 message with its PID segment.
IDENTIFIED_SCHEMAS = frozenset({"raw_phi", "mpi", "truth", "census"})
# Columns that tie a row to a person, in any zone.
PERSON_KEYS = frozenset(
    {
        "person_id",
        "person_key",
        "golden_id",
        "patient_id",
        "mrn",
        "source_id",
        "hospital_a_id",
        "clinic_b_id",
        "hospital_a_patient_id",
        "clinic_b_mrn",
    }
)
DIRECT = re.compile(
    r"^(mrn|clinic_b_mrn|resource_id|source_id|patient_id|hospital_a_id|clinic_b_id"
    r"|hospital_a_patient_id|encounter_id|document_id|visit_id)$"
    r"|^(given|family|first|last|middle)_names?$|alias|address|street|^city$|phone|telecom|email"
    r"|^(postal_code|postcode|zip|birth_date|dob)$"
    r"|^(resource|message|content|fields|note_text|value_text|value)$"
)
QUASI = re.compile(
    r"person|golden_id|gender|^sex$|race|ethnic|^state$|zip3|birth|death|deceased|aged_90"
    r"|location|(_date|_datetime|_time|_at|_start|_end)$"
)
# When the platform did something, not when something happened to a patient.
SYSTEM_TIMES = frozenset(
    {
        "loaded_at",
        "created_at",
        "updated_at",
        "standardised_at",
        "quarantined_at",
        "raised_at",
        "acknowledged_at",
        "logged_at",
        "applied_at",
        "held_at",
        "queued_at",
        "resolved_at",
        "generated_at",
        "received_at",
        "last_updated",
        "scanned_at",
        "scored_at",
        "validated_at",
    }
)
# Tables whose sensitivity is not in their column names.
SENSITIVE_TABLES = frozenset({"audit.events"})
OVERRIDES = {("audit.events", "statement"): "PHI.Quasi"}

PHI_TAGS = {
    "Direct": "Identifies a person on its own: name, contact details, full birth date, a "
    "source record number, free text or a raw record (HIPAA Safe Harbor identifiers).",
    "Quasi": "Can identify a person in combination with others: dates of care, "
    "demographics, places, pseudonymous keys, generalised or scrubbed identifiers.",
}


def phi_tag(schema: str, table: str, column: str) -> str | None:
    override = OVERRIDES.get((f"{schema}.{table}", column))
    if override:
        return override
    if column in SYSTEM_TIMES:
        return None
    if DIRECT.search(column):
        return "PHI.Direct" if schema in IDENTIFIED_SCHEMAS else "PHI.Quasi"
    if QUASI.search(column):
        return "PHI.Quasi"
    return None


def person_level(schema: str, table: str, columns: list[str]) -> bool:
    if f"{schema}.{table}" in SENSITIVE_TABLES:
        return True
    return any(c in PERSON_KEYS or (DIRECT.search(c) and c not in SYSTEM_TIMES) for c in columns)


def classify(schema: str, table: str, columns: list[str]) -> dict[str, list[str]]:
    """The PII and PHI tags for each column of one table."""
    if not person_level(schema, table, columns):
        return {column: ["PII.NonSensitive"] for column in columns}
    result: dict[str, list[str]] = {}
    for column in columns:
        phi = phi_tag(schema, table, column)
        result[column] = ["PII.Sensitive", *([phi] if phi else [])]
    return result


def _label(fqn: str) -> dict[str, Any]:
    return {
        "tagFQN": fqn,
        "source": "Classification",
        "labelType": "Automated",
        "state": "Suggested",
    }


def _reviewed(label: dict[str, Any]) -> bool:
    return label.get("labelType") != "Automated" or label.get("state") == "Confirmed"


def merged_tags(existing: list[dict[str, Any]], wanted: list[str]) -> list[dict[str, Any]]:
    """The column's tags after this run: other tags kept, reviewed PII/PHI tags kept, the
    rest of PII/PHI set to the suggestions. A classification the steward has reviewed is
    the steward's: no suggestion is added to it."""
    keep = [t for t in existing if not t["tagFQN"].startswith(OWNED) or _reviewed(t)]
    reviewed = {t["tagFQN"].split(".")[0] for t in keep if t["tagFQN"].startswith(OWNED)}
    return keep + [_label(fqn) for fqn in wanted if fqn.split(".")[0] not in reviewed]


def _key(tags: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    return sorted((t["tagFQN"], str(t.get("labelType")), str(t.get("state"))) for t in tags)


def ensure_phi_classification(catalog: httpx.Client) -> None:
    response = catalog.put(
        "/api/v1/classifications",
        json={
            "name": PHI,
            "description": "Protected health information: how a column could identify a "
            "patient (GOV-8). Suggested by catalog.classify, reviewed by the steward.",
            "mutuallyExclusive": True,
        },
    )
    response.raise_for_status()
    for name, description in PHI_TAGS.items():
        response = catalog.put(
            "/api/v1/tags", json={"name": name, "classification": PHI, "description": description}
        )
        response.raise_for_status()


def tables(catalog: httpx.Client) -> Iterator[dict[str, Any]]:
    params: dict[str, Any] = {
        "database": f"{SERVICE}.{DATABASE}",
        "fields": "columns,tags",
        "limit": 100,
    }
    while True:
        response = catalog.get("/api/v1/tables", params=params)
        response.raise_for_status()
        page = response.json()
        yield from page["data"]
        after = page.get("paging", {}).get("after")
        if not after:
            return
        params["after"] = after


def sync(catalog: httpx.Client) -> dict[str, int]:
    ensure_phi_classification(catalog)
    counts: Counter[str] = Counter()
    for entity in tables(catalog):
        schema = entity["databaseSchema"]["name"]
        columns = entity.get("columns") or []
        wanted = classify(schema, entity["name"], [c["name"] for c in columns])
        patch = []
        for index, column in enumerate(columns):
            existing = column.get("tags") or []
            tags = merged_tags(existing, wanted[column["name"]])
            for tag in tags:
                if tag["tagFQN"].startswith(OWNED):
                    counts[tag["tagFQN"]] += 1
                    counts["reviewed" if _reviewed(tag) else "suggested"] += 1
            if _key(tags) != _key(existing):
                patch.append({"op": "add", "path": f"/columns/{index}/tags", "value": tags})
        counts["tables"] += 1
        counts["columns"] += len(columns)
        if patch:
            response = catalog.patch(
                f"/api/v1/tables/{entity['id']}",
                content=json.dumps(patch),
                headers={"Content-Type": "application/json-patch+json"},
            )
            response.raise_for_status()
            counts["tables_changed"] += 1
    return dict(sorted(counts.items()))


def main() -> int:
    with httpx.Client(base_url=provision.catalog_url(), timeout=60) as catalog:
        provision.log_in(catalog, secret("OPENMETADATA_ADMIN_PASSWORD"))
        result = sync(catalog)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
