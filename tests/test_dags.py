"""FR-AF1: the DAGs' pinned inputs match the Makefile's (the DAGs need Airflow, so they are
read as text here; tests/infra/test_airflow.py checks them on the running Airflow)."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _makefile_value(name: str) -> str:
    match = re.search(rf"^{name} \?= (\S+)$", (ROOT / "Makefile").read_text(), re.MULTILINE)
    assert match, name
    return match.group(1)


def _dag_value(name: str) -> str:
    text = (ROOT / "airflow/dags/fhir_ingest.py").read_text()
    match = re.search(rf'^{name} = "([^"]+)"$', text, re.MULTILINE)
    assert match, name
    return match.group(1)


def test_fhir_ingest_pins_the_same_mimic_release_as_the_makefile() -> None:
    assert _dag_value("MIMIC_RELEASE") == _makefile_value("MIMIC_RELEASE")
    assert _dag_value("MIMIC_SUMS_SHA256") == _makefile_value("MIMIC_SUMS_SHA256")
