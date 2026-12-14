"""The live catalog (GOV-7): the warehouse's structure is in OpenMetadata, read by a login
that reads no rows, and the admin no longer answers to the first-start password."""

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
