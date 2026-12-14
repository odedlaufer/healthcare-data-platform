"""The live catalog (GOV-7): the warehouse's structure, the dbt models and the DAGs are in
OpenMetadata, with lineage from the FHIR resource types to the marts; the admin no longer
answers to the first-start password."""

import base64
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from catalog import ingest, provision
from hdp_env import secret

pytestmark = pytest.mark.catalog

DATABASE = f"{ingest.SERVICE}.{ingest.DATABASE}"


@pytest.fixture(scope="module")
def client() -> Iterator[httpx.Client]:
    with httpx.Client(base_url=provision.catalog_url(), timeout=60) as http:
        provision.wait_until_ready(http)
        provision.log_in(http, secret("OPENMETADATA_ADMIN_PASSWORD"))
        yield http


def _get(client: httpx.Client, path: str, **params: Any) -> Any:
    response = client.get(path, params=params)
    response.raise_for_status()
    return response.json()


def test_the_first_start_password_is_gone() -> None:
    password = base64.b64encode(provision.FIRST_START_PASSWORD.encode()).decode()
    with httpx.Client(base_url=provision.catalog_url(), timeout=60) as http:
        response = http.post(
            "/api/v1/users/login", json={"email": provision.ADMIN_EMAIL, "password": password}
        )
    assert response.status_code in (400, 401)


def test_every_platform_schema_is_catalogued(client: httpx.Client) -> None:
    schemas = _get(client, "/api/v1/databaseSchemas", database=DATABASE, limit=100)["data"]
    assert {schema["name"] for schema in schemas} == set(ingest.SCHEMAS)


def test_omop_tables_carry_their_columns(client: httpx.Client) -> None:
    person = _get(client, f"/api/v1/tables/name/{DATABASE}.cdm.person", fields="columns")
    columns = {column["name"] for column in person["columns"]}
    assert {"person_id", "gender_concept_id", "year_of_birth"} <= columns


def test_researcher_views_are_catalogued_as_views(client: httpx.Client) -> None:
    view = _get(client, f"/api/v1/tables/name/{DATABASE}.marts.researcher_readmissions_by_year")
    assert view["tableType"] == "View"


def test_identified_tables_are_catalogued_by_structure(client: httpx.Client) -> None:
    patient = _get(client, f"/api/v1/tables/name/{DATABASE}.raw_phi.fhir_patient", fields="columns")
    assert patient["columns"]


def test_the_dags_are_pipelines_with_their_tasks(client: httpx.Client) -> None:
    pipeline = _get(client, "/api/v1/pipelines/name/hdp_airflow.mpi_deid_omop", fields="tasks")
    tasks = {task["name"]: task for task in pipeline["tasks"]}
    assert {"mpi_match", "deid_build", "cdm_build", "dq12_gate"} <= set(tasks)
    assert tasks["deid_build"]["downstreamTasks"] == ["deid_notes"]


def test_dbt_models_carry_their_descriptions(client: httpx.Client) -> None:
    mart = _get(
        client, f"/api/v1/tables/name/{DATABASE}.marts.readmissions_30d", fields="dataModel"
    )
    assert mart["dataModel"]["modelType"] == "DBT"
    assert mart.get("description")


def _downstream(client: httpx.Client, kind: str, fqn: str) -> set[tuple[str, str]]:
    graph = _get(client, f"/api/v1/lineage/{kind}/name/{fqn}", upstreamDepth=0, downstreamDepth=1)
    start = graph["entity"]["id"]
    nodes = {node["id"]: (node["type"], node["fullyQualifiedName"]) for node in graph["nodes"]}
    return {
        nodes[edge["toEntity"]]
        for edge in graph.get("downstreamEdges", [])
        if edge["fromEntity"] == start and edge["toEntity"] in nodes
    }


@pytest.mark.parametrize(
    ("resource_type", "mart"),
    [
        ("Encounter", "marts.researcher_readmissions_by_year"),
        ("Patient", "cdm.person"),
    ],
)
def test_lineage_runs_from_the_fhir_resource_type_to_the_marts(
    client: httpx.Client, resource_type: str, mart: str
) -> None:
    """The PRD's Phase 6 gate: lineage visible from FHIR to the marts."""
    target = ("table", f"{DATABASE}.{mart}")
    seen: set[tuple[str, str]] = set()
    frontier = {("apiEndpoint", f"hdp_fhir.fhir_r4.{resource_type}")}
    for _ in range(12):
        if target in seen:
            break
        frontier = {nxt for kind, fqn in frontier for nxt in _downstream(client, kind, fqn)} - seen
        seen |= frontier
    assert target in seen, sorted(fqn for _, fqn in seen)


def _column_tags(client: httpx.Client, table: str) -> dict[str, set[str]]:
    entity = _get(client, f"/api/v1/tables/name/{DATABASE}.{table}", fields="columns,tags")
    return {c["name"]: {t["tagFQN"] for t in c.get("tags") or []} for c in entity["columns"]}


def test_identifiers_carry_pii_and_phi_tags(client: httpx.Client) -> None:
    """GOV-8: suggested on every column, for the steward to review."""
    patient = _column_tags(client, "raw_phi.fhir_patient")
    assert {"PII.Sensitive", "PHI.Direct"} <= patient["mrn"]
    assert {"PII.Sensitive", "PHI.Quasi"} <= patient["gender"]
    person = _column_tags(client, "deid.person")
    assert "PHI.Quasi" in person["birth_date"]
    assert not any(tag.startswith("PHI.Direct") for tags in person.values() for tag in tags)
    view = _column_tags(client, "marts.researcher_readmissions_by_year")
    assert all(
        tags & {"PII.Sensitive", "PII.NonSensitive"} == {"PII.NonSensitive"}
        for tags in view.values()
    )


def test_every_column_has_exactly_one_pii_tag(client: httpx.Client) -> None:
    for table in ("raw_phi.fhir_encounter", "cdm.person", "marts.readmissions_30d", "ops.dqd_run"):
        for column, tags in _column_tags(client, table).items():
            assert len({t for t in tags if t.startswith("PII.")}) == 1, (table, column)


def test_the_glossary_defines_the_measures_with_owners(client: httpx.Client) -> None:
    """GOV-9: OMOP tables, concept sets, readmission and HbA1c definitions, with owners."""
    for fqn, owner in (
        ("hdp_clinical.measures.readmission_30d", "clinical_analytics"),
        ("hdp_clinical.measures.hba1c_control", "clinical_analytics"),
        ("hdp_clinical.concept_sets.hba1c_test", "data_stewards"),
        ("hdp_clinical.omop_cdm.person", "data_engineering"),
    ):
        term = _get(client, f"/api/v1/glossaryTerms/name/{fqn}", fields="owners")
        assert [o["name"] for o in term["owners"]] == [owner], fqn
        assert term["description"]


def test_tables_carry_their_glossary_terms(client: httpx.Client) -> None:
    mart = _get(client, f"/api/v1/tables/name/{DATABASE}.marts.readmissions_30d", fields="tags")
    terms = {t["tagFQN"] for t in mart["tags"] if t["source"] == "Glossary"}
    assert "hdp_clinical.measures.readmission_30d" in terms
    person = _get(client, f"/api/v1/tables/name/{DATABASE}.cdm.person", fields="tags")
    assert "hdp_clinical.omop_cdm.person" in {t["tagFQN"] for t in person["tags"]}


def _test_cases(client: httpx.Client, table: str) -> list[dict[str, Any]]:
    link = f"<#E::table::{DATABASE}.{table}>"
    cases: list[dict[str, Any]] = _get(
        client,
        "/api/v1/dataQuality/testCases",
        entityLink=link,
        includeAllTests=True,
        fields="testCaseResult,testDefinition",
        limit=200,
    )["data"]
    return cases


def test_dbt_test_results_are_on_their_tables(client: httpx.Client) -> None:
    """GOV-10: dbt's tests, with their last result, on the tables they check."""
    cases = _test_cases(client, "cdm.person")
    assert cases
    assert any(case.get("testCaseResult") for case in cases)


def test_the_dqd_summary_is_on_each_checked_cdm_table(client: httpx.Client) -> None:
    """GOV-10: the DQD summary on each table (needs make cdm-dqd before the sync)."""
    for table in ("cdm.person", "cdm.visit_occurrence", "cdm.measurement"):
        dqd = [c for c in _test_cases(client, table) if c["name"] == "ohdsi_dqd"]
        assert len(dqd) == 1, table
        result = dqd[0]["testCaseResult"]
        assert result["testCaseStatus"] in ("Success", "Failed")
        assert "DQD checks passed" in result["result"]
