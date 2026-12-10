"""DQ-12: DQD's results against the publish gate (FR-CDM7)."""

import json
from pathlib import Path
from typing import Any

import pytest

from ohdsi.dqd_gate import main, read_results, summarise


def _check(name: str = "isRequired", category: str = "Conformance", **flags: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "checkName": name,
        "category": category,
        "failed": 0,
        "passed": 1,
        "isError": 0,
        "notApplicable": 0,
    }
    result.update(flags)
    return result


def test_errors_count_as_failed_and_not_applicable_is_not_evaluated() -> None:
    summary = summarise(
        [
            _check(),
            _check("plausibleValueLow", "Plausibility", failed=1, passed=0),
            _check("fkClass", "Conformance", isError=1, passed=0),
            _check("measureValueCompleteness", "Completeness", notApplicable=1, passed=0),
        ]
    )
    assert (summary.checks, summary.evaluated) == (4, 3)
    assert (summary.passed, summary.failed, summary.errors, summary.not_applicable) == (1, 1, 1, 1)
    assert summary.pass_rate == pytest.approx(1 / 3)
    assert summary.by_category == {
        "Conformance": {"passed": 1, "failed": 1},
        "Plausibility": {"passed": 0, "failed": 1},
    }


def test_the_gate_needs_95_percent_and_every_required_field() -> None:
    passing = [_check("plausibleValueLow", "Plausibility")] * 95 + [
        _check("plausibleValueLow", "Plausibility", failed=1, passed=0)
    ] * 5
    assert summarise(passing).gate_passed
    assert not summarise([*passing, _check(failed=1, passed=0)]).gate_passed  # required failed
    assert not summarise(passing[5:] + passing[-6:]).gate_passed  # 94 of 100
    assert not summarise([]).gate_passed


def test_snake_case_results_are_read_too() -> None:
    summary = summarise(
        [
            {
                "check_name": "isRequired",
                "category": "Conformance",
                "failed": 1,
                "is_error": 0,
                "not_applicable": 0,
            }
        ]
    )
    assert summary.required_failed == 1


def test_main_exits_1_when_the_gate_fails(tmp_path: Path) -> None:
    path = tmp_path / "dqd_results.json"
    path.write_text(json.dumps({"CheckResults": [_check(failed=1, passed=0)]}))
    assert read_results(path)[0]["checkName"] == "isRequired"
    assert main([str(path), "--no-record"]) == 1
    path.write_text(json.dumps({"CheckResults": [_check()]}))
    assert main([str(path), "--no-record"]) == 0


def test_a_file_without_results_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "dqd_results.json"
    path.write_text(json.dumps({"Overview": {}}))
    with pytest.raises(ValueError, match="CheckResults"):
        read_results(path)
