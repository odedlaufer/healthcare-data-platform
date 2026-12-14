"""Lineage outside dbt (GOV-7): the DAGs become pipelines with their tasks in order, the FHIR
resource types become API endpoints, and every Python step before dbt is an edge that names its
DAG and task."""

import json
from typing import Any

import httpx
import pytest

from catalog import lineage, provision

DAGS: dict[str, dict[str, Any]] = {
    "fhir_ingest": {
        "doc_md": "fhir_ingest (FR-AF1): land each source.\n\nMore detail.",
        "tasks": [
            {"task_id": "hospital_a_export", "downstream_task_ids": ["hospital_a_flatten"]},
            {"task_id": "hospital_a_flatten", "downstream_task_ids": [], "operator_name": "Bash"},
        ],
    },
    "mpi_deid_omop": {"description": "From raw to CDM.", "tasks": []},
    "audit_load": {"tasks": []},
}


def _airflow(request: httpx.Request) -> httpx.Response:
    parts = request.url.path.strip("/").split("/")  # api v2 dags <id> details|tasks
    dag = DAGS[parts[3]]
    if parts[4] == "details":
        return httpx.Response(200, json={k: v for k, v in dag.items() if k != "tasks"})
    return httpx.Response(200, json={"tasks": dag["tasks"]})


class FakeCatalog:
    def __init__(self, missing: str | None = None) -> None:
        self.missing = missing
        self.puts: list[tuple[str, dict[str, Any]]] = []
        self.gets: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "PUT":
            body = json.loads(request.content)
            self.puts.append((path, body))
            if path == "/api/v1/lineage":
                return httpx.Response(200)
            return httpx.Response(200, json={"id": f"id-{body['name']}", **body})
        self.gets.append(path)
        fqn = path.rsplit("/", 1)[-1]
        if fqn == self.missing:
            return httpx.Response(404)
        return httpx.Response(200, json={"id": f"id:{fqn}"})


def _sync(fake: FakeCatalog) -> dict[str, int]:
    catalog = httpx.Client(base_url="http://om", transport=httpx.MockTransport(fake.handle))
    airflow = httpx.Client(base_url="http://af", transport=httpx.MockTransport(_airflow))
    return lineage.sync(catalog, airflow)


def test_each_dag_becomes_a_pipeline_with_its_tasks_in_order() -> None:
    fake = FakeCatalog()
    _sync(fake)
    pipelines = {body["name"]: body for path, body in fake.puts if path == "/api/v1/pipelines"}
    assert set(pipelines) == set(lineage.PIPELINES)
    ingest = pipelines["fhir_ingest"]
    assert ingest["service"] == lineage.PIPELINE_SERVICE
    assert ingest["description"] == "fhir_ingest (FR-AF1): land each source."
    assert ingest["tasks"] == [
        {"name": "hospital_a_export", "downstreamTasks": ["hospital_a_flatten"]},
        {"name": "hospital_a_flatten", "downstreamTasks": [], "taskType": "Bash"},
    ]
    assert pipelines["mpi_deid_omop"]["description"] == "From raw to CDM."
    assert "description" not in pipelines["audit_load"]


def test_each_fhir_resource_type_becomes_an_endpoint() -> None:
    fake = FakeCatalog()
    _sync(fake)
    endpoints = [body for path, body in fake.puts if path == "/api/v1/apiEndpoints"]
    assert [e["name"] for e in endpoints] == list(lineage.FHIR_TABLES)
    assert {e["apiCollection"] for e in endpoints} == {"hdp_fhir.fhir_r4"}


def test_every_edge_names_its_pipeline_and_task() -> None:
    fake = FakeCatalog()
    result = _sync(fake)
    edges = [body["edge"] for path, body in fake.puts if path == "/api/v1/lineage"]
    assert len(edges) == result["edges"] == len(lineage.edges())
    first = edges[0]
    assert first["fromEntity"] == {"id": "id:hdp_fhir.fhir_r4.Patient", "type": "apiEndpoint"}
    assert first["toEntity"] == {
        "id": "id:hdp_warehouse.healthcare.raw_phi.fhir_patient",
        "type": "table",
    }
    assert first["lineageDetails"]["pipeline"] == {
        "id": "id:hdp_airflow.fhir_ingest",
        "type": "pipeline",
    }
    assert all(edge["description"].count(".") >= 1 for edge in edges)


def test_entities_are_looked_up_once_each() -> None:
    fake = FakeCatalog()
    _sync(fake)
    assert len(fake.gets) == len(set(fake.gets))


def test_a_missing_table_says_what_to_run() -> None:
    fake = FakeCatalog(missing="hdp_warehouse.healthcare.mpi.person_record")
    with pytest.raises(LookupError, match="make catalog-sync"):
        _sync(fake)


def test_the_edges_reach_the_de_identified_zone_from_every_resource_type() -> None:
    graph: dict[str, set[str]] = {}
    for edge in lineage.edges():
        graph.setdefault(edge.source[1], set()).add(edge.target[1])
    for kind, raw in lineage.FHIR_TABLES.items():
        reached: set[str] = set()
        todo = [f"hdp_fhir.fhir_r4.{kind}"]
        while todo:
            for nxt in graph.get(todo.pop(), set()) - reached:
                reached.add(nxt)
                todo.append(nxt)
        name = "person" if kind == "Patient" else raw.removeprefix("fhir_")
        assert f"hdp_warehouse.healthcare.deid.{name}" in reached, kind


def test_airflow_log_in_sets_the_bearer() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content) == {"username": "admin", "password": "pw"}
        return httpx.Response(201, json={"access_token": "af-jwt"})

    client = httpx.Client(base_url="http://af", transport=httpx.MockTransport(handle))
    lineage.airflow_log_in(client, "pw")
    assert client.headers["Authorization"] == "Bearer af-jwt"


def test_main_prints_counts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(lineage, "secret", lambda name: f"value-of-{name}")
    monkeypatch.setattr(provision, "log_in", lambda client, password: False)
    monkeypatch.setattr(lineage, "airflow_log_in", lambda client, password: None)
    monkeypatch.setattr(lineage, "sync", lambda catalog, airflow: {"edges": 3})
    assert lineage.main() == 0
    assert json.loads(capsys.readouterr().out) == {"edges": 3}
