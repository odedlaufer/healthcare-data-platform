"""DQ-12: the OHDSI Data Quality Dashboard's results against the publish gate (FR-CDM7).

Reads the results file DQD writes (data/ohdsi/dqd/dqd_results.json) and checks the PRD's
gate: at least 95% of the evaluated checks pass, and every required-field conformance check
(DQD's ``isRequired``) passes. A check that DQD could not run (an SQL error) counts as failed;
a check that does not apply (no data for it) is not evaluated, as DQD counts them.

The summary, by category, is recorded in ops.dqd_run, so the pass rate can be followed run
after run (OBS-2); the full results are in results.dqdashboard_results.

Usage (normally through `make cdm-dqd`):
    uv run python -m ohdsi.dqd_gate data/ohdsi/dqd/dqd_results.json [--no-record]
"""

import argparse
import json
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from hdp_env import warehouse_dsn

PASS_RATE = 0.95
REQUIRED_CHECK = "isRequired"


def field_of(check: Mapping[str, Any], camel: str, snake: str) -> Any:
    """A result field, whichever case DQD wrote the file in."""
    return check.get(camel, check.get(snake))


def flag(check: Mapping[str, Any], camel: str, snake: str) -> bool:
    return str(field_of(check, camel, snake) or 0) in ("1", "1.0", "True", "true")


@dataclass(frozen=True, slots=True)
class Summary:
    checks: int = 0
    not_applicable: int = 0
    errors: int = 0
    passed: int = 0
    failed: int = 0
    required_failed: int = 0
    by_category: dict[str, dict[str, int]] = field(default_factory=dict)

    @property
    def evaluated(self) -> int:
        return self.passed + self.failed + self.errors

    @property
    def pass_rate(self) -> float | None:
        return self.passed / self.evaluated if self.evaluated else None

    @property
    def gate_passed(self) -> bool:
        rate = self.pass_rate
        return rate is not None and rate >= PASS_RATE and self.required_failed == 0


def summarise(results: Iterable[Mapping[str, Any]]) -> Summary:
    counts = {"checks": 0, "not_applicable": 0, "errors": 0, "passed": 0, "failed": 0}
    required_failed = 0
    by_category: dict[str, dict[str, int]] = defaultdict(lambda: {"passed": 0, "failed": 0})
    for check in results:
        counts["checks"] += 1
        if flag(check, "notApplicable", "not_applicable"):
            counts["not_applicable"] += 1
            continue
        category = str(field_of(check, "category", "category") or "unknown")
        if flag(check, "isError", "is_error"):
            outcome = "errors"
        elif flag(check, "failed", "failed"):
            outcome = "failed"
        else:
            outcome = "passed"
        counts[outcome] += 1
        by_category[category]["passed" if outcome == "passed" else "failed"] += 1
        if outcome != "passed" and field_of(check, "checkName", "check_name") == REQUIRED_CHECK:
            required_failed += 1
    return Summary(
        **counts, required_failed=required_failed, by_category=dict(sorted(by_category.items()))
    )


def read_results(path: Path) -> list[dict[str, Any]]:
    document = json.loads(path.read_text())
    results = document.get("CheckResults", document.get("check_results"))
    if not isinstance(results, list):
        raise ValueError(f"{path}: no CheckResults list")
    return results


def record(conn: psycopg.Connection[Any], run: str, source_file: str, summary: Summary) -> None:
    conn.execute("SET LOCAL ROLE engineer")
    conn.execute(
        "INSERT INTO ops.dqd_run (run_id, source_file, checks, not_applicable, errors, passed,"
        " failed, required_failed, by_category) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            run,
            source_file,
            summary.checks,
            summary.not_applicable,
            summary.errors,
            summary.passed,
            summary.failed,
            summary.required_failed,
            Jsonb(summary.by_category),
        ),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("results", type=Path, help="DQD's results JSON")
    parser.add_argument("--no-record", action="store_true", help="do not record in ops")
    args = parser.parse_args(argv)
    summary = summarise(read_results(args.results))
    run = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    if not args.no_record:
        with psycopg.connect(warehouse_dsn()) as conn:
            record(conn, run, str(args.results), summary)
    rate = summary.pass_rate
    print(
        json.dumps(
            {
                "run": run,
                "checks": summary.checks,
                "evaluated": summary.evaluated,
                "passed": summary.passed,
                "failed": summary.failed,
                "errors": summary.errors,
                "not_applicable": summary.not_applicable,
                "pass_rate": None if rate is None else round(rate, 4),
                "required_failed": summary.required_failed,
                "by_category": summary.by_category,
                "dq12_passed": summary.gate_passed,
            },
            indent=2,
        )
    )
    if not summary.gate_passed:
        print(
            f"DQ-12 failed: needs a pass rate >= {PASS_RATE} and no failed {REQUIRED_CHECK} check",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
