"""DQD results on the catalog's tables (GOV-10): one test case per CDM table DQD checked, its
result counted as the DQ-12 gate counts, recorded once per DQD run."""

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from catalog import provision, quality


def _check(table: str, outcome: str, category: str = "Plausibility") -> dict[str, Any]:
    return {
        "cdmTableName": table,
        "category": category,
        "checkName": "plausibleValueLow",
        "failed": 1 if outcome == "failed" else 0,
        "isError": 1 if outcome == "error" else 0,
        "notApplicable": 1 if outcome == "na" else 0,
    }


CHECKS = [
    _check("PERSON", "passed"),
    _check("PERSON", "passed"),
    _check("MEASUREMENT", "passed"),
    _check("MEASUREMENT", "failed"),
    _check("MEASUREMENT", "error", "Conformance"),
    _check("NOTE", "na"),
    _check("COHORT", "passed"),
    {"checkName": "measureValueCompleteness", "failed": 0},
]


@pytest.fixture
def results(tmp_path: Path) -> Path:
    path = tmp_path / "dqd_results.json"
    path.write_text(json.dumps({"CheckResults": CHECKS}))
    os.utime(path, (1_700_000_000, 1_700_000_000))
    return path


def test_checks_are_grouped_by_table_in_lower_case() -> None:
    assert sorted(quality.by_table(CHECKS)) == ["cohort", "measurement", "note", "person"]


def test_a_table_with_a_failing_or_erroring_check_fails() -> None:
    result = quality.table_result(quality.by_table(CHECKS)["measurement"], 5)
    assert result is not None
    assert result["testCaseStatus"] == "Failed"
    assert result["timestamp"] == 5
    assert result["result"] == (
        "1 of 3 DQD checks passed; 1 failed, 1 could not run (Conformance 1, Plausibility 1)"
    )
    values = {v["name"]: v["value"] for v in result["testResultValue"]}
    assert values == {"passed": "1", "failed": "1", "errors": "1", "notApplicable": "0"}


def test_a_clean_table_succeeds_and_one_with_nothing_applicable_is_skipped() -> None:
    tables = quality.by_table(CHECKS)
    person = quality.table_result(tables["person"], 5)
    assert person is not None
    assert person["testCaseStatus"] == "Success"
    assert person["result"] == "2 of 2 DQD checks passed"
    assert quality.table_result(tables["note"], 5) is None


class FakeCatalog:
    def __init__(self) -> None:
        self.cases: list[dict[str, Any]] = []
        self.results: dict[str, list[dict[str, Any]]] = {}
        self.definitions: list[dict[str, Any]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/api/v1/tables/name/"):
            return httpx.Response(404 if path.endswith(".cohort") else 200, json={})
        body = json.loads(request.content)
        if path.endswith("/testDefinitions"):
            self.definitions.append(body)
            return httpx.Response(200, json=body)
        if path.endswith("/testCases"):
            self.cases.append(body)
            table = body["entityLink"].removeprefix("<#E::table::").removesuffix(">")
            return httpx.Response(200, json={"fullyQualifiedName": f"{table}.{body['name']}"})
        fqn = path.removeprefix("/api/v1/dataQuality/testCases/testCaseResults/")
        self.results.setdefault(fqn, []).append(body)
        return httpx.Response(200, json=body)


def test_sync_records_one_result_per_checked_table(results: Path) -> None:
    fake = FakeCatalog()
    client = httpx.Client(base_url="http://om", transport=httpx.MockTransport(fake.handle))
    counts = quality.sync(client, results)
    assert counts == {
        "tables": 2,
        "success": 1,
        "failed": 1,
        "not_applicable": 1,
        "not_catalogued": 1,
    }
    assert fake.definitions[0]["name"] == quality.DEFINITION
    assert {c["entityLink"] for c in fake.cases} == {
        "<#E::table::hdp_warehouse.healthcare.cdm.measurement>",
        "<#E::table::hdp_warehouse.healthcare.cdm.person>",
    }
    person = fake.results["hdp_warehouse.healthcare.cdm.person.ohdsi_dqd"]
    assert [r["timestamp"] for r in person] == [1_700_000_000_000]


def test_main_skips_without_results(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert quality.main([str(tmp_path / "none.json")]) == 0
    assert "make cdm-dqd" in capsys.readouterr().err


def test_main_prints_counts(
    results: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(quality, "secret", lambda name: "pw")
    monkeypatch.setattr(provision, "log_in", lambda client, password: False)
    seen: list[Path] = []

    def fake_sync(client: httpx.Client, path: Path) -> dict[str, int]:
        seen.append(path)
        return {"tables": 2}

    monkeypatch.setattr(quality, "sync", fake_sync)
    assert quality.main([str(results)]) == 0
    assert seen == [results]
    assert json.loads(capsys.readouterr().out) == {"tables": 2}
