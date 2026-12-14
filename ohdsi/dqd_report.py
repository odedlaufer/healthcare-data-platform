"""The DQD sample report for the docs site (PRD 8.4, docs.yml): docs/dqd-report.md.

Written from the last DQD run's results file (data/ohdsi/dqd/dqd_results.json), with the
same counting as the DQ-12 gate: the pass rate, by category, by CDM table, and the checks that
failed, worst first. Check results are counts and percentages over the CDM; no record or
value from it is included.

Usage (normally through `make dqd-report`, after make cdm-dqd; commit the file it writes):
    uv run python -m ohdsi.dqd_report [data/ohdsi/dqd/dqd_results.json] [docs/dqd-report.md]
"""

import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ohdsi.dqd_gate import PASS_RATE, field_of, flag, read_results, summarise

RESULTS = Path("data/ohdsi/dqd/dqd_results.json")
REPORT = Path("docs/dqd-report.md")
FAILED_SHOWN = 40


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{100 * value:.1f}%"


def _failing(check: dict[str, Any]) -> bool:
    return not flag(check, "notApplicable", "not_applicable") and (
        flag(check, "failed", "failed") or flag(check, "isError", "is_error")
    )


def _violated(check: dict[str, Any]) -> float:
    try:
        return float(field_of(check, "pctViolatedRows", "pct_violated_rows") or 0)
    except (TypeError, ValueError):
        return 0.0


def render(results: list[dict[str, Any]], run_at: str) -> str:
    summary = summarise(results)
    lines = [
        "# OHDSI Data Quality Dashboard: sample report",
        "",
        f"The last DQD run on the platform's CDM ({run_at}), counted as the DQ-12 gate counts:",
        f"checks that did not apply are left out, and the gate needs {_percent(PASS_RATE)}",
        "with no failed required check. Synthetic data only; counts and rates, no records.",
        "",
        f"- Checks: {summary.checks:,}, of which {summary.not_applicable:,} did not apply",
        f"- Evaluated: {summary.evaluated:,}; passed {summary.passed:,}, failed"
        f" {summary.failed:,}, could not run {summary.errors:,}",
        f"- Pass rate: **{_percent(summary.pass_rate)}**; DQ-12"
        f" {'passed' if summary.gate_passed else 'failed'}",
        "",
        "## By category",
        "",
        "| Category | Passed | Failed | Pass rate |",
        "| --- | --- | --- | --- |",
    ]
    for category, counts in summary.by_category.items():
        total = counts["passed"] + counts["failed"]
        rate = counts["passed"] / total if total else None
        lines.append(
            f"| {category} | {counts['passed']:,} | {counts['failed']:,} | {_percent(rate)} |"
        )
    tables: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for check in results:
        table = field_of(check, "cdmTableName", "cdm_table_name")
        if table:
            tables[str(table).lower()].append(check)
    lines += ["", "## By CDM table", "", "| Table | Passed | Failed or could not run | Pass rate |"]
    lines.append("| --- | --- | --- | --- |")
    for table, checks in sorted(tables.items()):
        part = summarise(checks)
        if part.evaluated:
            lines.append(
                f"| {table} | {part.passed:,} | {part.failed + part.errors:,} |"
                f" {_percent(part.pass_rate)} |"
            )
    failing = sorted((c for c in results if _failing(c)), key=_violated, reverse=True)
    lines += [
        "",
        f"## Failed checks ({len(failing):,}; the {min(len(failing), FAILED_SHOWN)} worst)",
        "",
        "| Check | Table | Field | Rows violating | Threshold |",
        "| --- | --- | --- | --- | --- |",
    ]
    for check in failing[:FAILED_SHOWN]:
        threshold = field_of(check, "thresholdValue", "threshold_value")
        lines.append(
            f"| {field_of(check, 'checkName', 'check_name')}"
            f" | {str(field_of(check, 'cdmTableName', 'cdm_table_name') or '').lower()}"
            f" | {str(field_of(check, 'cdmFieldName', 'cdm_field_name') or '').lower()}"
            f" | {'error' if flag(check, 'isError', 'is_error') else _percent(_violated(check))}"
            f" | {'' if threshold in (None, '') else f'{threshold}%'} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    results_file = Path(args[0]) if args else RESULTS
    report = Path(args[1]) if len(args) > 1 else REPORT
    if not results_file.is_file():
        print(f"no DQD results at {results_file}: run make cdm-dqd", file=sys.stderr)
        return 1
    run_at = datetime.fromtimestamp(results_file.stat().st_mtime, UTC).strftime("%Y-%m-%d")
    report.write_text(render(read_results(results_file), run_at))
    print(f"wrote {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
