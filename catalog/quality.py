"""Data-quality results on each table in the catalog (GOV-10, ADR-016).

Two sources, both shown on a table's Data Observability tab:

- dbt tests (DQ-10, DQ-11, DQ-15): the dbt workflow (``catalog.ingest dbt``) reads them from
  the build's run results, each test on the table or column it checks.
- The OHDSI Data Quality Dashboard (DQ-12): this adds one test case, ``ohdsi_dqd``, on each
  CDM table DQD checked, and records the last DQD run on it: how many of the table's checks
  passed, failed or could not run, counted as the DQ-12 gate counts them
  (``ohdsi.dqd_gate.summarise``). A table with any failed or erroring check shows Failed;
  the platform's gate is on the pass rate across all tables, which ops.dqd_run keeps.

Idempotent: the test definition and the test cases are created or updated by name, and a
result is recorded at the time of the DQD run, so the same run is recorded once.

Usage (normally through `make catalog-sync`; after make cdm-dqd):
    uv run python -m catalog.quality [data/ohdsi/dqd/dqd_results.json]
"""

import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import httpx

from catalog import provision
from catalog.ingest import DATABASE, SERVICE
from hdp_env import secret
from ohdsi.dqd_gate import field_of, read_results, summarise

DEFAULT_RESULTS = (
    Path(__file__).resolve().parents[1] / "data" / "ohdsi" / "dqd" / "dqd_results.json"
)
DEFINITION = "ohdsiDqdChecks"
TEST_CASE = "ohdsi_dqd"


def by_table(results: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    tables: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for check in results:
        table = field_of(check, "cdmTableName", "cdm_table_name")
        if table:
            tables[str(table).lower()].append(check)
    return dict(sorted(tables.items()))


def table_result(checks: list[dict[str, Any]], timestamp: int) -> dict[str, Any] | None:
    """The table's test result, or None when none of its checks applied."""
    summary = summarise(checks)
    if not summary.evaluated:
        return None
    failing = summary.failed + summary.errors
    categories = ", ".join(
        f"{name} {counts['failed']}"
        for name, counts in summary.by_category.items()
        if counts["failed"]
    )
    text = f"{summary.passed} of {summary.evaluated} DQD checks passed"
    if failing:
        text += f"; {summary.failed} failed, {summary.errors} could not run ({categories})"
    return {
        "timestamp": timestamp,
        "testCaseStatus": "Failed" if failing else "Success",
        "result": text,
        "testResultValue": [
            {"name": "passed", "value": str(summary.passed)},
            {"name": "failed", "value": str(summary.failed)},
            {"name": "errors", "value": str(summary.errors)},
            {"name": "notApplicable", "value": str(summary.not_applicable)},
        ],
    }


def ensure_definition(catalog: httpx.Client) -> None:
    response = catalog.put(
        "/api/v1/dataQuality/testDefinitions",
        json={
            "name": DEFINITION,
            "displayName": "OHDSI DQD checks",
            "description": "The OHDSI Data Quality Dashboard's checks on one OMOP CDM table "
            "(conformance, completeness, plausibility), as run by make cdm-dqd (DQ-12).",
            "entityType": "TABLE",
            "testPlatforms": ["Other"],
        },
    )
    response.raise_for_status()


def sync(catalog: httpx.Client, results_file: Path) -> dict[str, int]:
    ensure_definition(catalog)
    timestamp = int(results_file.stat().st_mtime * 1000)
    counts = {"tables": 0, "success": 0, "failed": 0, "not_applicable": 0, "not_catalogued": 0}
    for table, checks in by_table(read_results(results_file)).items():
        fqn = f"{SERVICE}.{DATABASE}.cdm.{table}"
        if catalog.get(f"/api/v1/tables/name/{fqn}").status_code == 404:
            counts["not_catalogued"] += 1
            continue
        result = table_result(checks, timestamp)
        if result is None:
            counts["not_applicable"] += 1
            continue
        response = catalog.put(
            "/api/v1/dataQuality/testCases",
            json={
                "name": TEST_CASE,
                "displayName": "OHDSI DQD",
                "description": "The last OHDSI Data Quality Dashboard run's checks on this table.",
                "testDefinition": DEFINITION,
                "entityLink": f"<#E::table::{fqn}>",
            },
        )
        response.raise_for_status()
        case_fqn = response.json()["fullyQualifiedName"]
        response = catalog.post(
            f"/api/v1/dataQuality/testCases/testCaseResults/{case_fqn}", json=result
        )
        response.raise_for_status()
        counts["tables"] += 1
        counts["success" if result["testCaseStatus"] == "Success" else "failed"] += 1
    return counts


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    results_file = Path(args[0]) if args else DEFAULT_RESULTS
    if not results_file.is_file():
        print(f"no DQD results at {results_file}, skipped: run make cdm-dqd", file=sys.stderr)
        return 0
    with httpx.Client(base_url=provision.catalog_url(), timeout=60) as catalog:
        provision.log_in(catalog, secret("OPENMETADATA_ADMIN_PASSWORD"))
        result = sync(catalog, results_file)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
