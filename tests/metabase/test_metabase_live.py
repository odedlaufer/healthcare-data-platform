"""The live dashboards (FR-ADT5, FR-AN6): every question runs through its data source, and
each source's login reads its own views and nothing beyond them."""

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from hdp_env import secret
from metabase import provision

pytestmark = pytest.mark.metabase

QUESTIONS = [(board, q) for board in provision.BOARDS for q in board.questions]
# What each source's login must be refused (the census and research logins are also refused
# the identified zone; every login is refused audit.events).
FORBIDDEN = [
    (provision.CENSUS, "SELECT person_key FROM census.bed_state"),
    (provision.CENSUS, "SELECT mrn FROM raw_phi.fhir_patient"),
    (provision.RESEARCH, "SELECT person_id FROM marts.readmissions_30d"),
    (provision.RESEARCH, "SELECT person_id FROM cdm.person"),
    (provision.QUALITY, "SELECT code FROM ops.unmapped_codes LIMIT 1"),
    (provision.QUALITY, "SELECT person_key FROM deid.person"),
    (provision.GOVERNANCE, "SELECT statement FROM audit.events"),
    (provision.GOVERNANCE, "SELECT mrn FROM raw_phi.fhir_patient"),
]


@pytest.fixture(scope="module")
def client() -> Iterator[httpx.Client]:
    with httpx.Client(base_url=provision.metabase_url(), timeout=120) as http:
        provision.wait_until_ready(http)
        provision.log_in(http, secret("METABASE_ADMIN_PASSWORD"))
        yield http


def _run_sql(client: httpx.Client, source: provision.Source, sql: str) -> dict[str, Any]:
    database = provision.find(client.get("/api/database").json(), source.name)
    assert database is not None, source.name
    response = client.post(
        "/api/dataset",
        json={"type": "native", "native": {"query": sql}, "database": database["id"]},
    )
    body: dict[str, Any] = response.json()
    return body


@pytest.mark.parametrize("board", provision.BOARDS, ids=lambda b: b.name)
def test_each_dashboard_shows_its_questions(client: httpx.Client, board: provision.Board) -> None:
    found = provision.find(client.get("/api/dashboard").json(), board.name)
    assert found is not None
    detail = client.get(f"/api/dashboard/{found['id']}").json()
    assert {d["card"]["name"] for d in detail["dashcards"]} == {q.name for q in board.questions}


@pytest.mark.parametrize(("board", "question"), QUESTIONS, ids=lambda x: getattr(x, "name", ""))
def test_every_question_runs(
    client: httpx.Client, board: provision.Board, question: provision.Question
) -> None:
    result = _run_sql(client, board.source, question.sql)
    assert result.get("status") == "completed", result.get("error")


@pytest.mark.parametrize(("source", "sql"), FORBIDDEN, ids=lambda x: getattr(x, "user", x))
def test_each_login_cannot_read_beyond_its_views(
    client: httpx.Client, source: provision.Source, sql: str
) -> None:
    result = _run_sql(client, source, sql)
    assert result.get("status") == "failed"
    assert "permission denied" in str(result.get("error", "")).lower()
