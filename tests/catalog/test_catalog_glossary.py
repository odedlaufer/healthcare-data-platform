"""The business glossary (GOV-9): OMOP tables, concept sets and measures, each with an owning
team, attached to the tables they describe; the condition groups come from the dbt seed."""

import csv
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from catalog import glossary, provision


def test_every_term_has_a_known_owner_and_parent() -> None:
    terms = glossary.terms()
    names = [t.name for t in terms]
    assert len(names) == len(set(names))
    seen: set[str] = set()
    for term in terms:
        assert term.owner in glossary.TEAMS
        assert term.parent is None or term.parent in seen, term.name
        seen.add(term.name)


def test_the_prd_terms_are_there() -> None:
    names = {t.name for t in glossary.terms()}
    assert {"readmission_30d", "hba1c_control", "hba1c_test", "person", "measurement"} <= names


def test_measures_point_to_adr_013_and_their_marts() -> None:
    readmission = next(t for t in glossary.terms() if t.name == "readmission_30d")
    assert readmission.owner == "clinical_analytics"
    assert readmission.references == (glossary.ADR_013,)
    assert "marts.researcher_readmissions_by_year" in readmission.assets


def test_condition_groups_follow_the_seed() -> None:
    with glossary.SEED.open(newline="") as handle:
        seeded = {row["condition_group"] for row in csv.DictReader(handle)}
    groups = glossary.condition_groups()
    assert {t.name.removeprefix("condition_group_") for t in groups} == seeded
    assert groups[0].name == "condition_group_diabetes"


def test_condition_groups_read_any_seed(tmp_path: Path) -> None:
    seed = tmp_path / "groups.csv"
    seed.write_text(
        "condition_group,priority,ancestor_concept_id,snomed_code\n"
        "sepsis,2,132797,91302008\nasthma,1,317009,195967001\nasthma,1,317009,233678006\n"
    )
    groups = glossary.condition_groups(seed)
    assert [t.name for t in groups] == ["condition_group_asthma", "condition_group_sepsis"]
    assert "195967001, 233678006" in groups[0].description
    assert "317009" in groups[0].description


class FakeCatalog:
    def __init__(self) -> None:
        self.puts: list[tuple[str, dict[str, Any]]] = []
        self.tags: dict[str, list[dict[str, Any]] | None] = {}
        self.patches = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "PUT":
            body = json.loads(request.content)
            self.puts.append((path, body))
            fqn = f"{body['parent']}.{body['name']}" if "parent" in body else body["name"]
            if path.endswith("glossaryTerms") and "parent" not in body:
                fqn = f"{body['glossary']}.{body['name']}"
            return httpx.Response(200, json={"id": f"id-{body['name']}", "fullyQualifiedName": fqn})
        if request.method == "PATCH":
            self.patches += 1
            table = path.rsplit("/", 1)[-1]
            (op,) = json.loads(request.content)
            current = self.tags.get(table) or []
            self.tags[table] = [
                *current,
                *(op["value"] if op["path"] == "/tags" else [op["value"]]),
            ]
            return httpx.Response(200, json={})
        table = path.rsplit("/", 1)[-1]
        if table.endswith("missing"):
            return httpx.Response(404)
        entity: dict[str, Any] = {"id": table}
        if self.tags.get(table) is not None:
            entity["tags"] = self.tags[table]
        return httpx.Response(200, json=entity)


def _client(fake: FakeCatalog) -> httpx.Client:
    return httpx.Client(base_url="http://om", transport=httpx.MockTransport(fake.handle))


def test_sync_creates_teams_glossary_and_terms_with_owners() -> None:
    fake = FakeCatalog()
    counts = glossary.sync(_client(fake))
    teams = [b for p, b in fake.puts if p == "/api/v1/teams"]
    assert {t["name"] for t in teams} == set(glossary.TEAMS)
    (glossary_body,) = [b for p, b in fake.puts if p == "/api/v1/glossaries"]
    assert glossary_body["owners"] == [{"id": "id-data_stewards", "type": "team"}]
    terms = {b["name"]: b for p, b in fake.puts if p == "/api/v1/glossaryTerms"}
    assert terms["readmission_30d"]["owners"] == [{"id": "id-clinical_analytics", "type": "team"}]
    assert terms["readmission_30d"]["parent"] == "hdp_clinical.measures"
    assert "parent" not in terms["measures"]
    assert counts["terms"] == len(glossary.terms())
    assert counts["table_links_added"] == len(
        {(t.name, a) for t in glossary.terms() for a in t.assets}
    )


def test_a_second_sync_tags_nothing_again() -> None:
    fake = FakeCatalog()
    glossary.sync(_client(fake))
    patches = fake.patches
    counts = glossary.sync(_client(fake))
    assert fake.patches == patches
    assert counts["table_links_added"] == 0


def test_a_missing_table_says_what_to_run() -> None:
    with pytest.raises(LookupError, match="make catalog-sync"):
        glossary.tag_table(_client(FakeCatalog()), "marts.missing", "hdp_clinical.x")


def test_main_prints_counts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(glossary, "secret", lambda name: "pw")
    monkeypatch.setattr(provision, "log_in", lambda client, password: False)
    monkeypatch.setattr(glossary, "sync", lambda client: {"terms": 1})
    assert glossary.main() == 0
    assert json.loads(capsys.readouterr().out) == {"terms": 1}
