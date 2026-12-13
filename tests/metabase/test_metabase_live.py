"""The live census dashboard (FR-ADT5): every question runs, and Metabase's login for it can
read the census counts and nothing else."""

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from hdp_env import secret
from metabase import provision

pytestmark = pytest.mark.metabase


@pytest.fixture(scope="module")
def client() -> Iterator[httpx.Client]:
    with httpx.Client(base_url=provision.metabase_url(), timeout=120) as http:
        provision.wait_until_ready(http)
        provision.log_in(http, secret("METABASE_ADMIN_PASSWORD"))
        yield http


def _run_sql(client: httpx.Client, sql: str) -> dict[str, Any]:
    source = provision.find(client.get("/api/database").json(), provision.CENSUS_SOURCE)
    assert source is not None
    response = client.post(
        "/api/dataset",
        json={"type": "native", "native": {"query": sql}, "database": source["id"]},
    )
    body: dict[str, Any] = response.json()
    return body


def test_the_dashboard_shows_every_question(client: httpx.Client) -> None:
    board = provision.find(client.get("/api/dashboard").json(), provision.DASHBOARD)
    assert board is not None
    detail = client.get(f"/api/dashboard/{board['id']}").json()
    names = {dashcard["card"]["name"] for dashcard in detail["dashcards"]}
    assert names == {question.name for question in provision.QUESTIONS}


@pytest.mark.parametrize("question", provision.QUESTIONS, ids=lambda q: q.name)
def test_every_question_runs(client: httpx.Client, question: provision.Question) -> None:
    result = _run_sql(client, question.sql)
    assert result.get("status") == "completed", result.get("error")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT person_key FROM census.bed_state",
        "SELECT visit_id FROM census.visit_state",
        "SELECT mrn FROM raw_phi.fhir_patient",
        "SELECT person_id FROM cdm.person",
    ],
)
def test_the_dashboard_login_cannot_read_beyond_the_counts(client: httpx.Client, sql: str) -> None:
    result = _run_sql(client, sql)
    assert result.get("status") == "failed"
    assert "permission denied" in str(result.get("error", "")).lower()
