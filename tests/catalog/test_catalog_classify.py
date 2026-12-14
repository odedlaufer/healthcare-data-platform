"""PII and PHI tags (GOV-8): every column gets one PII tag; identifiers get PHI.Direct in the
zones that hold them as received and PHI.Quasi elsewhere; suggestions never overwrite a tag
the steward has reviewed, and a second run changes nothing."""

import json
from typing import Any

import httpx
import pytest

from catalog import classify, provision


def _phi(schema: str, table: str, columns: list[str]) -> dict[str, str | None]:
    tags = classify.classify(schema, table, columns)
    return {c: next((t for t in tags[c] if t.startswith("PHI.")), None) for c in columns}


def test_raw_patient_identifiers_are_direct() -> None:
    phi = _phi(
        "raw_phi",
        "fhir_patient",
        ["mrn", "family_name", "given_names", "birth_date", "postal_code", "phone", "resource"],
    )
    assert set(phi.values()) == {"PHI.Direct"}


def test_dates_and_demographics_are_quasi() -> None:
    phi = _phi("raw_phi", "fhir_patient", ["mrn", "gender", "state", "deceased_at", "race_code"])
    assert phi == {
        "mrn": "PHI.Direct",
        "gender": "PHI.Quasi",
        "state": "PHI.Quasi",
        "deceased_at": "PHI.Quasi",
        "race_code": "PHI.Quasi",
    }


def test_identifier_shaped_columns_outside_the_identified_zones_are_quasi() -> None:
    phi = _phi("deid", "document_reference", ["person_key", "note_text", "type_code"])
    assert phi == {"person_key": "PHI.Quasi", "note_text": "PHI.Quasi", "type_code": None}


def test_the_census_keeps_identifiers_as_received() -> None:
    phi = _phi("census", "held_event", ["control_id", "visit_id", "message", "event_at"])
    assert phi["visit_id"] == phi["message"] == "PHI.Direct"
    assert phi["event_at"] == "PHI.Quasi"


def test_system_times_and_staff_names_are_not_phi() -> None:
    phi = _phi("raw_phi", "fhir_condition", ["patient_id", "loaded_at", "onset_at", "code"])
    assert phi == {
        "patient_id": "PHI.Direct",
        "loaded_at": None,
        "onset_at": "PHI.Quasi",
        "code": None,
    }
    assert classify.classify("ops", "phi_scan_finding", ["table_name", "column_name"]) == {
        "table_name": ["PII.NonSensitive"],
        "column_name": ["PII.NonSensitive"],
    }


def test_every_column_of_a_person_level_table_is_sensitive() -> None:
    tags = classify.classify("cdm", "condition_occurrence", ["person_id", "condition_concept_id"])
    assert tags == {
        "person_id": ["PII.Sensitive", "PHI.Quasi"],
        "condition_concept_id": ["PII.Sensitive"],
    }


def test_aggregates_are_not_sensitive() -> None:
    tags = classify.classify("marts", "researcher_readmissions_by_year", ["discharge_year", "n"])
    assert tags == {"discharge_year": ["PII.NonSensitive"], "n": ["PII.NonSensitive"]}


def test_audit_statements_are_sensitive() -> None:
    tags = classify.classify("audit", "events", ["event_id", "user_name", "statement"])
    assert tags == {
        "event_id": ["PII.Sensitive"],
        "user_name": ["PII.Sensitive"],
        "statement": ["PII.Sensitive", "PHI.Quasi"],
    }


def _tag(fqn: str, label_type: str = "Automated", state: str = "Suggested") -> dict[str, Any]:
    return {"tagFQN": fqn, "source": "Classification", "labelType": label_type, "state": state}


def test_a_reviewed_classification_is_kept() -> None:
    existing = [
        _tag("PHI.Quasi", state="Confirmed"),
        _tag("PII.Sensitive"),
        _tag("Tier.Tier1", "Manual"),
    ]
    merged = classify.merged_tags(existing, ["PII.Sensitive", "PHI.Direct"])
    assert [(t["tagFQN"], t["state"]) for t in merged] == [
        ("PHI.Quasi", "Confirmed"),
        ("Tier.Tier1", "Suggested"),
        ("PII.Sensitive", "Suggested"),
    ]


def test_a_manual_tag_counts_as_reviewed() -> None:
    merged = classify.merged_tags(
        [_tag("PII.NonSensitive", "Manual", "Confirmed")], ["PII.Sensitive"]
    )
    assert [t["tagFQN"] for t in merged] == ["PII.NonSensitive"]


class FakeCatalog:
    def __init__(self, tables: list[dict[str, Any]]) -> None:
        self.tables = tables
        self.patches: list[tuple[str, list[dict[str, Any]]]] = []
        self.puts: list[dict[str, Any]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "PUT":
            self.puts.append(json.loads(request.content))
            return httpx.Response(200, json={})
        if request.method == "PATCH":
            assert request.headers["Content-Type"] == "application/json-patch+json"
            ops = json.loads(request.content)
            self.patches.append((path, ops))
            table = next(t for t in self.tables if path.endswith(t["id"]))
            for op in ops:
                index = int(op["path"].split("/")[2])
                table["columns"][index]["tags"] = op["value"]
            return httpx.Response(200, json=table)
        after = request.url.params.get("after")
        start = int(after or 0)
        page = self.tables[start : start + 1]
        paging = {"after": str(start + 1)} if start + 1 < len(self.tables) else {}
        return httpx.Response(200, json={"data": page, "paging": paging})


def _table(ident: str, schema: str, name: str, columns: list[str]) -> dict[str, Any]:
    return {
        "id": ident,
        "name": name,
        "databaseSchema": {"name": schema},
        "columns": [{"name": c, "tags": []} for c in columns],
    }


@pytest.fixture
def fake() -> FakeCatalog:
    return FakeCatalog(
        [
            _table("t1", "raw_phi", "fhir_patient", ["mrn", "gender", "loaded_at"]),
            _table("t2", "marts", "researcher_ed_visits_by_hour", ["arrival_hour", "visits"]),
        ]
    )


def _sync(fake: FakeCatalog) -> dict[str, int]:
    client = httpx.Client(base_url="http://om", transport=httpx.MockTransport(fake.handle))
    return classify.sync(client)


def test_sync_creates_the_phi_classification_and_tags_every_page(fake: FakeCatalog) -> None:
    counts = _sync(fake)
    assert fake.puts[0]["name"] == "PHI"
    assert {p["name"] for p in fake.puts[1:]} == {"Direct", "Quasi"}
    assert counts["tables"] == 2
    assert counts["columns"] == 5
    assert counts["PII.Sensitive"] == 3
    assert counts["PII.NonSensitive"] == 2
    assert counts["PHI.Direct"] == 1
    assert counts["PHI.Quasi"] == 1
    mrn = fake.tables[0]["columns"][0]["tags"]
    assert {t["tagFQN"] for t in mrn} == {"PII.Sensitive", "PHI.Direct"}
    assert {t["state"] for t in mrn} == {"Suggested"}


def test_a_second_sync_changes_nothing(fake: FakeCatalog) -> None:
    _sync(fake)
    patched = len(fake.patches)
    counts = _sync(fake)
    assert len(fake.patches) == patched
    assert "tables_changed" not in counts


def test_a_steward_review_survives_a_sync(fake: FakeCatalog) -> None:
    _sync(fake)
    gender = fake.tables[0]["columns"][1]
    gender["tags"] = [
        _tag("PII.Sensitive", state="Confirmed"),
        _tag("PHI.Direct", "Manual", "Confirmed"),
    ]
    counts = _sync(fake)
    assert [t["tagFQN"] for t in gender["tags"]] == ["PII.Sensitive", "PHI.Direct"]
    assert counts["reviewed"] == 2


def test_main_prints_counts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(classify, "secret", lambda name: "pw")
    monkeypatch.setattr(provision, "log_in", lambda client, password: False)
    monkeypatch.setattr(classify, "sync", lambda client: {"tables": 1})
    assert classify.main() == 0
    assert json.loads(capsys.readouterr().out) == {"tables": 1}
