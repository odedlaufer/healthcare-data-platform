"""FR-AF1: the DAGs' pinned inputs match the Makefile's (the DAGs need Airflow, so they are
read as text here; tests/infra/test_airflow.py checks them on the running Airflow)."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _makefile_value(name: str) -> str:
    match = re.search(rf"^{name} \?= (\S+)$", (ROOT / "Makefile").read_text(), re.MULTILINE)
    assert match, name
    return match.group(1)


def _dag_value(name: str, dag: str = "fhir_ingest") -> str:
    text = (ROOT / f"airflow/dags/{dag}.py").read_text()
    match = re.search(rf'^{name} = "([^"]+)"$', text, re.MULTILINE)
    assert match, name
    return match.group(1)


def test_fhir_ingest_pins_the_same_mimic_release_as_the_makefile() -> None:
    assert _dag_value("MIMIC_RELEASE") == _makefile_value("MIMIC_RELEASE")
    assert _dag_value("MIMIC_SUMS_SHA256") == _makefile_value("MIMIC_SUMS_SHA256")


def test_mpi_deid_omop_scores_the_same_clinic_b_as_the_makefile() -> None:
    assert _dag_value("CLINIC_B_NOISE", "mpi_deid_omop") == _makefile_value("CLINIC_B_NOISE")
    assert _dag_value("CLINIC_B_SEED", "mpi_deid_omop") == _makefile_value("CLINIC_B_SEED")


def test_mpi_deid_omop_waits_for_every_source_fhir_ingest_lands() -> None:
    ingest = (ROOT / "airflow/dags/fhir_ingest.py").read_text()
    omop = (ROOT / "airflow/dags/mpi_deid_omop.py").read_text()
    for source in ("hospital_a", "mimic", "clinic_b"):
        assert f'raw_zone("{source}")' in ingest
        assert f'"{source}"' in omop


def test_vocab_refresh_defaults_to_the_makefile_release() -> None:
    release = _dag_value("VOCAB_RELEASE", "vocab_refresh")
    assert _makefile_value("VOCAB_DIR") == f"data/vocab/{release}"
