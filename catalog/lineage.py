"""Lineage from the FHIR resource types to the marts, and the Airflow DAGs (GOV-7, ADR-016).

dbt's lineage, from the de-identified zone through the CDM to the marts, comes from its
manifest (``catalog.ingest dbt``). This adds what dbt does not see, the steps that are Python:

- The Airflow DAGs as pipelines (service ``hdp_airflow``), each with its tasks and their order,
  read from Airflow's API.
- The FHIR resource types as API endpoints (service ``hdp_fhir``, collection ``fhir_r4``).
- An edge for each step before dbt: resource type to raw table (fhir_ingest), raw patients to
  the patient index (mpi_standardise, mpi_match), raw tables and the index to the de-identified
  zone (deid_build, deid_notes), each naming its DAG and task.

Idempotent: everything is created or updated by name, and an edge that exists is left as is.
Writes as the admin; prints counts only.

Usage (normally through `make catalog-sync`; needs Airflow up, make airflow-up):
    uv run python -m catalog.lineage
"""

import json
import os
import sys
from dataclasses import dataclass
from typing import Any

import httpx

from catalog import provision
from catalog.ingest import DATABASE, SERVICE
from hdp_env import secret

PIPELINE_SERVICE = "hdp_airflow"
API_SERVICE = "hdp_fhir"
API_COLLECTION = "fhir_r4"
# The platform's DAGs that move data (the smoke and worker checks move none).
PIPELINES = ("fhir_ingest", "mpi_deid_omop", "audit_load")
# The FHIR resource types flattened into typed raw tables (ingest.flatten.SPECS).
FHIR_TABLES = {
    "Patient": "fhir_patient",
    "Encounter": "fhir_encounter",
    "Condition": "fhir_condition",
    "Observation": "fhir_observation",
    "MedicationRequest": "fhir_medication_request",
    "Procedure": "fhir_procedure",
    "Immunization": "fhir_immunization",
    "DocumentReference": "fhir_document_reference",
}
# The clinical tables deid.build carries from raw_phi.fhir_<name> to deid.<name>.
DEID_CLINICAL = (
    "encounter",
    "condition",
    "observation",
    "medication_request",
    "procedure",
    "immunization",
)


@dataclass(frozen=True, slots=True)
class Edge:
    source: tuple[str, str]  # (entity type, fully qualified name)
    target: tuple[str, str]
    pipeline: str
    task: str


def table(name: str) -> tuple[str, str]:
    return ("table", f"{SERVICE}.{DATABASE}.{name}")


def endpoint(resource_type: str) -> tuple[str, str]:
    return ("apiEndpoint", f"{API_SERVICE}.{API_COLLECTION}.{resource_type}")


def edges() -> list[Edge]:
    result = [
        Edge(
            endpoint(kind),
            table(f"raw_phi.{raw}"),
            "fhir_ingest",
            "hospital_a_flatten, mimic_flatten",
        )
        for kind, raw in FHIR_TABLES.items()
    ]
    standardise = "mpi_standardise"
    result += [
        Edge(
            table("raw_phi.fhir_patient"), table("mpi.person_record"), "mpi_deid_omop", standardise
        ),
        Edge(
            table("raw_phi.clinic_b_patient"),
            table("mpi.person_record"),
            "mpi_deid_omop",
            standardise,
        ),
        Edge(table("mpi.person_record"), table("mpi.person_links"), "mpi_deid_omop", "mpi_match"),
        Edge(table("mpi.person_record"), table("mpi.golden_person"), "mpi_deid_omop", "mpi_match"),
    ]
    build = "deid_build"
    result += [
        Edge(table("mpi.golden_person"), table("deid.person_map"), "mpi_deid_omop", build),
        Edge(table("mpi.person_links"), table("deid.person"), "mpi_deid_omop", build),
        Edge(table("deid.person_map"), table("deid.person"), "mpi_deid_omop", build),
        Edge(table("raw_phi.fhir_patient"), table("deid.person"), "mpi_deid_omop", build),
        Edge(table("raw_phi.clinic_b_patient"), table("deid.person"), "mpi_deid_omop", build),
    ]
    for name in DEID_CLINICAL:
        result += [
            Edge(table(f"raw_phi.fhir_{name}"), table(f"deid.{name}"), "mpi_deid_omop", build),
            Edge(table("deid.person_map"), table(f"deid.{name}"), "mpi_deid_omop", build),
        ]
    result += [
        Edge(
            table("raw_phi.fhir_document_reference"),
            table("deid.document_reference"),
            "mpi_deid_omop",
            "deid_notes",
        ),
        Edge(
            table("deid.person_map"),
            table("deid.document_reference"),
            "mpi_deid_omop",
            "deid_notes",
        ),
    ]
    return result


def airflow_url() -> str:
    return os.environ.get("HDP_AIRFLOW_URL", "http://127.0.0.1:48080")


def airflow_log_in(client: httpx.Client, password: str) -> None:
    response = client.post("/auth/token", json={"username": "admin", "password": password})
    response.raise_for_status()
    client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"


def _summary(doc: str | None) -> str | None:
    """A DAG's documentation up to its first blank line."""
    if not doc:
        return None
    return doc.strip().split("\n\n", 1)[0].replace("\n", " ")


def dag_pipeline(airflow: httpx.Client, dag_id: str) -> dict[str, Any]:
    """The pipeline OpenMetadata should hold for a DAG: its summary, tasks and their order."""
    details = airflow.get(f"/api/v2/dags/{dag_id}/details")
    details.raise_for_status()
    response = airflow.get(f"/api/v2/dags/{dag_id}/tasks")
    response.raise_for_status()
    tasks = [
        {
            "name": task["task_id"],
            "downstreamTasks": sorted(task.get("downstream_task_ids") or []),
            **({"taskType": task["operator_name"]} if task.get("operator_name") else {}),
        }
        for task in sorted(response.json()["tasks"], key=lambda t: t["task_id"])
    ]
    info = details.json()
    body: dict[str, Any] = {
        "name": dag_id,
        "service": PIPELINE_SERVICE,
        "sourceUrl": f"{airflow_url()}/dags/{dag_id}",
        "tasks": tasks,
    }
    summary = _summary(info.get("doc_md")) or info.get("description")
    if summary:
        body["description"] = summary
    return body


def _put(catalog: httpx.Client, path: str, body: dict[str, Any]) -> dict[str, Any]:
    response = catalog.put(path, json=body)
    response.raise_for_status()
    result: dict[str, Any] = response.json() if response.content else {}
    return result


ENTITY_PATHS = {"table": "tables", "apiEndpoint": "apiEndpoints", "pipeline": "pipelines"}


def entity_id(catalog: httpx.Client, kind: str, fqn: str) -> str:
    response = catalog.get(f"/api/v1/{ENTITY_PATHS[kind]}/name/{fqn}")
    if response.status_code == 404:
        raise LookupError(f"{kind} {fqn} is not in the catalog: run make catalog-sync")
    response.raise_for_status()
    return str(response.json()["id"])


def sync(catalog: httpx.Client, airflow: httpx.Client) -> dict[str, int]:
    _put(
        catalog,
        "/api/v1/services/pipelineServices",
        {
            "name": PIPELINE_SERVICE,
            "serviceType": "Airflow",
            "description": "The platform's Airflow: the DAGs that move data between zones.",
        },
    )
    for dag_id in PIPELINES:
        _put(catalog, "/api/v1/pipelines", dag_pipeline(airflow, dag_id))
    _put(
        catalog,
        "/api/v1/services/apiServices",
        {
            "name": API_SERVICE,
            "serviceType": "Rest",
            "description": "FHIR R4 sources: Hospital A's HAPI FHIR server and the MIMIC-IV demo.",
        },
    )
    _put(
        catalog,
        "/api/v1/apiCollections",
        {"name": API_COLLECTION, "service": API_SERVICE, "description": "FHIR R4 resource types."},
    )
    for kind, raw in FHIR_TABLES.items():
        _put(
            catalog,
            "/api/v1/apiEndpoints",
            {
                "name": kind,
                "apiCollection": f"{API_SERVICE}.{API_COLLECTION}",
                "requestMethod": "GET",
                "description": f"FHIR R4 {kind} resources, flattened into raw_phi.{raw}.",
            },
        )
    ids: dict[tuple[str, str], str] = {}

    def resolve(ref: tuple[str, str]) -> str:
        if ref not in ids:
            ids[ref] = entity_id(catalog, *ref)
        return ids[ref]

    lineage = edges()
    for edge in lineage:
        pipeline = resolve(("pipeline", f"{PIPELINE_SERVICE}.{edge.pipeline}"))
        _put(
            catalog,
            "/api/v1/lineage",
            {
                "edge": {
                    "fromEntity": {"id": resolve(edge.source), "type": edge.source[0]},
                    "toEntity": {"id": resolve(edge.target), "type": edge.target[0]},
                    "description": f"{edge.pipeline}.{edge.task}",
                    "lineageDetails": {
                        "pipeline": {"id": pipeline, "type": "pipeline"},
                        "source": "Manual",
                    },
                }
            },
        )
    return {"pipelines": len(PIPELINES), "api_endpoints": len(FHIR_TABLES), "edges": len(lineage)}


def main() -> int:
    with (
        httpx.Client(base_url=provision.catalog_url(), timeout=60) as catalog,
        httpx.Client(base_url=airflow_url(), timeout=60) as airflow,
    ):
        provision.log_in(catalog, secret("OPENMETADATA_ADMIN_PASSWORD"))
        airflow_log_in(airflow, secret("AIRFLOW_ADMIN_PASSWORD"))
        result = sync(catalog, airflow)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
