"""Airflow (FR-AF*): every component is healthy, the API requires authentication, a DAG runs end
to end on the LocalExecutor, and the worker runs the platform's own code against the stack."""

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any

import pytest

from hdp_env import secret

pytestmark = pytest.mark.airflow

BASE_URL = os.environ.get("HDP_AIRFLOW_URL", "http://127.0.0.1:48080")
SMOKE_DAG = "hdp_smoke"
WORKER_DAG = "hdp_worker_check"
INGEST_DAG = "fhir_ingest"
# Each source's tasks, in order (FR-AF1).
INGEST_CHAINS = (
    ("hospital_a_export", "hospital_a_validate", "hospital_a_flatten"),
    ("mimic_download", "mimic_validate", "mimic_flatten"),
    ("clinic_b_load",),
)
OMOP_DAG = "mpi_deid_omop"
# From the raw zone to a checked CDM, one task after another (FR-AF2).
OMOP_CHAIN = (
    "mpi_standardise",
    "mpi_match",
    "mpi_score",
    "deid_build",
    "deid_notes",
    "phi_scan_deid",
    "cdm_build",
    "phi_scan",
    "dq11_gate",
    "dqd",
    "dq12_gate",
    "achilles",
)
COMPONENTS = ("metadatabase", "scheduler", "triggerer", "dag_processor")


def _request(path: str, method: str = "GET", body: Any = None, token: str | None = None) -> Any:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(  # noqa: S310
        f"{BASE_URL}{path}", data=data, headers=headers, method=method
    )
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
        return json.loads(response.read() or b"null")


@pytest.fixture(scope="module")
def token() -> str:
    password = secret("AIRFLOW_ADMIN_PASSWORD")
    result = _request("/auth/token", "POST", {"username": "admin", "password": password})
    return str(result["access_token"])


def test_all_components_healthy() -> None:
    health = _request("/api/v2/monitor/health")
    assert {name: health[name]["status"] for name in COMPONENTS} == dict.fromkeys(
        COMPONENTS, "healthy"
    )


def test_api_requires_authentication() -> None:
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _request("/api/v2/dags")
    assert excinfo.value.code == 401


def test_wrong_password_is_rejected() -> None:
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _request("/auth/token", "POST", {"username": "admin", "password": "wrong"})
    assert excinfo.value.code == 401


def test_dags_import_without_errors(token: str) -> None:
    assert _request("/api/v2/importErrors", token=token)["total_entries"] == 0
    dag_ids = {dag["dag_id"] for dag in _request("/api/v2/dags", token=token)["dags"]}
    assert {SMOKE_DAG, WORKER_DAG, INGEST_DAG, OMOP_DAG, "audit_load", "vocab_refresh"} <= dag_ids


def test_fhir_ingest_runs_each_source_in_order(token: str) -> None:
    tasks = _request(f"/api/v2/dags/{INGEST_DAG}/tasks", token=token)["tasks"]
    downstream = {task["task_id"]: set(task["downstream_task_ids"]) for task in tasks}
    assert set(downstream) == {task for chain in INGEST_CHAINS for task in chain}
    for chain in INGEST_CHAINS:
        for task, after in zip(chain, (*chain[1:], None), strict=True):
            assert downstream[task] == ({after} if after else set()), task


def test_mpi_deid_omop_runs_its_steps_in_order(token: str) -> None:
    tasks = _request(f"/api/v2/dags/{OMOP_DAG}/tasks", token=token)["tasks"]
    downstream = {task["task_id"]: set(task["downstream_task_ids"]) for task in tasks}
    assert set(downstream) == set(OMOP_CHAIN)
    for task, after in zip(OMOP_CHAIN, (*OMOP_CHAIN[1:], None), strict=True):
        assert downstream[task] == ({after} if after else set()), task


VOCAB_CHAIN = (
    "load_next",
    "validate",
    "prepare",
    "test_build",
    "dqd_next",
    "compare",
    "switch",
    "cdm_build",
    "cleanup",
)


def test_vocab_refresh_switches_only_after_testing(token: str) -> None:
    """FR-AF3: load beside, validate, test-build, DQD, compare, and only then switch."""
    tasks = _request("/api/v2/dags/vocab_refresh/tasks", token=token)["tasks"]
    downstream = {task["task_id"]: set(task["downstream_task_ids"]) for task in tasks}
    assert set(downstream) == set(VOCAB_CHAIN)
    for task, after in zip(VOCAB_CHAIN, (*VOCAB_CHAIN[1:], None), strict=True):
        assert downstream[task] == ({after} if after else set()), task


def _run_to_completion(dag_id: str, token: str, timeout: float = 120) -> str:
    """Trigger a DAG run, wait for it to finish and return its state; the DAG is paused
    again afterwards."""
    path = f"/api/v2/dags/{dag_id}"
    _request(path, "PATCH", {"is_paused": False}, token)
    try:
        run = _request(f"{path}/dagRuns", "POST", {"logical_date": None}, token)
        run_path = f"{path}/dagRuns/{run['dag_run_id']}"
        deadline = time.monotonic() + timeout
        state = str(run["state"])
        while state not in {"success", "failed"} and time.monotonic() < deadline:
            time.sleep(3)
            state = str(_request(run_path, token=token)["state"])
        return state
    finally:
        _request(path, "PATCH", {"is_paused": True}, token)


def test_smoke_dag_runs_to_success(token: str) -> None:
    assert _run_to_completion(SMOKE_DAG, token) == "success"


def test_worker_runs_platform_code_against_the_stack(token: str) -> None:
    """The platform's interpreter and mounted code import the pipeline and reach Postgres and
    the landing zone by their names on the Compose network."""
    assert _run_to_completion(WORKER_DAG, token) == "success"
