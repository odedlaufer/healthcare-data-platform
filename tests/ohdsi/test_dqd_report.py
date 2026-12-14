"""The DQD sample report (PRD 8.4): counted as DQ-12 counts, by category and table, the worst
failures first, and no value from the CDM."""

import json
from pathlib import Path
from typing import Any

from ohdsi import dqd_report


def _check(
    table: str, outcome: str, pct: float = 0.0, category: str = "Plausibility"
) -> dict[str, Any]:
    return {
        "checkName": "plausibleValueLow",
        "cdmTableName": table,
        "cdmFieldName": "VALUE_AS_NUMBER",
        "category": category,
        "failed": 1 if outcome == "failed" else 0,
        "isError": 1 if outcome == "error" else 0,
        "notApplicable": 1 if outcome == "na" else 0,
        "pctViolatedRows": pct,
        "thresholdValue": 5,
    }


CHECKS = [
    *[_check("PERSON", "passed")] * 18,
    _check("MEASUREMENT", "failed", 0.02),
    _check("MEASUREMENT", "failed", 0.4),
    _check("NOTE", "error", category="Conformance"),
    _check("NOTE", "na"),
]


def test_the_report_counts_as_the_gate_and_lists_the_worst_failures_first() -> None:
    text = dqd_report.render(CHECKS, "2026-12-14")
    assert "Pass rate: **85.7%**; DQ-12 failed" in text
    assert "| Plausibility | 18 | 2 | 90.0% |" in text
    assert "| Conformance | 0 | 1 | 0.0% |" in text
    assert "| measurement | 0 | 2 | 0.0% |" in text
    assert "| person | 18 | 0 | 100.0% |" in text
    failed = [line for line in text.splitlines() if line.startswith("| plausibleValueLow")]
    assert [line.split(" | ")[3] for line in failed] == ["40.0%", "2.0%", "error"]
    assert "## Failed checks (3; the 3 worst)" in text


def test_main_writes_the_report(tmp_path: Path) -> None:
    results = tmp_path / "dqd_results.json"
    results.write_text(json.dumps({"CheckResults": CHECKS}))
    report = tmp_path / "dqd-report.md"
    assert dqd_report.main([str(results), str(report)]) == 0
    assert report.read_text().startswith("# OHDSI Data Quality Dashboard")
    assert dqd_report.main([str(tmp_path / "missing.json"), str(report)]) == 1
