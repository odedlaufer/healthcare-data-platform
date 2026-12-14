"""Metabase provisioning (FR-ADT5, FR-AN6): first start creates the admin; every data source
logs in as its own narrow role; every run finds what exists by name, so running it again
creates nothing; each dashboard's questions read only what its role may read."""

import json
import re
from typing import Any

import httpx
import pytest

from metabase import provision

PASSWORDS = {source.password_secret: f"{source.user}-pw" for source in provision.SOURCES}


class FakeMetabase:
    """Just enough of Metabase's API, in memory."""

    def __init__(self, set_up: bool = False) -> None:
        self.set_up = set_up
        self.objects: dict[str, list[dict[str, Any]]] = {
            "database": [],
            "card": [],
            "dashboard": [],
        }
        self.calls: list[tuple[str, str]] = []
        self.dashcards: dict[int, list[dict[str, Any]]] = {}

    def handle(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        self.calls.append((method, path))
        body = json.loads(request.content) if request.content else {}
        if path == "/api/health":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/api/session/properties":
            return httpx.Response(200, json={"has-user-setup": self.set_up, "setup-token": "t"})
        if path == "/api/setup":
            self.set_up = True
            return httpx.Response(200, json={"id": "s"})
        if path == "/api/session":
            return httpx.Response(200, json={"id": "session"})
        kind, _, ident = path.removeprefix("/api/").partition("/")
        items = self.objects[kind]
        if method == "GET":
            return httpx.Response(200, json={"data": items} if kind == "database" else items)
        if method == "POST":
            items.append({"id": len(items) + 1, **body})
            return httpx.Response(200, json=items[-1])
        if method == "PUT":
            item = next(i for i in items if i["id"] == int(ident))
            item.update({k: v for k, v in body.items() if k != "dashcards"})
            if "dashcards" in body:
                self.dashcards[int(ident)] = body["dashcards"]
            return httpx.Response(200, json=item)
        return httpx.Response(404)


def _run(fake: FakeMetabase) -> dict[str, Any]:
    client = httpx.Client(base_url="http://metabase", transport=httpx.MockTransport(fake.handle))
    return provision.provision(client, "admin-pw", PASSWORDS)


def test_first_start_creates_the_admin_sources_questions_and_dashboards() -> None:
    fake = FakeMetabase()
    result = _run(fake)
    assert ("POST", "/api/setup") in fake.calls
    sources = {d["name"]: d["details"] for d in fake.objects["database"]}
    for source in provision.SOURCES:
        assert sources[source.name]["user"] == source.user
        assert sources[source.name]["password"] == f"{source.user}-pw"
        assert sources[source.name]["schema-filters-patterns"] == source.schema
    assert set(result["dashboards"]) == {board.name for board in provision.BOARDS}
    questions = sum(len(board.questions) for board in provision.BOARDS)
    assert len(fake.objects["card"]) == questions
    assert sum(len(cards) for cards in fake.dashcards.values()) == questions


def test_running_again_creates_nothing_new() -> None:
    fake = FakeMetabase()
    _run(fake)
    fake.calls.clear()
    _run(fake)
    assert ("POST", "/api/setup") not in fake.calls
    assert not [call for call in fake.calls if call[0] == "POST" and call[1] != "/api/session"]


def test_question_names_are_unique() -> None:
    names = [q.name for board in provision.BOARDS for q in board.questions]
    assert len(names) == len(set(names))


ALLOWED = {
    "census": {"census.census_by_unit", "census.census_by_hour"},
    "marts": {
        "marts.researcher_readmissions_by_year",
        "marts.researcher_length_of_stay",
        "marts.researcher_diabetes_hba1c",
        "marts.researcher_ed_visits_by_hour",
    },
    "ops": {
        "ops.dqd_run",
        "ops.mapping_rate",
        "ops.match_score",
        "ops.phi_scan",
        "ops.census_check",
    },
    "audit": {"audit.identified_access_by_day", "audit.alerts_by_day"},
}


@pytest.mark.parametrize("board", provision.BOARDS, ids=lambda b: b.name)
def test_each_dashboard_reads_only_what_its_role_may(board: provision.Board) -> None:
    for question in board.questions:
        tables = set(
            re.findall(
                r"\b(?:census|marts|ops|audit|cdm|deid|raw_phi|mpi)\.[a-z0-9_]+", question.sql
            )
        )
        assert tables <= ALLOWED[board.source.schema], question.name


def test_a_refused_login_just_after_a_restart_is_tried_again() -> None:
    answers = iter([401, 401, 200])
    sleeps: list[float] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/session/properties":
            return httpx.Response(200, json={"has-user-setup": True})
        status = next(answers)
        return httpx.Response(status, json={"id": "session"} if status == 200 else {})

    client = httpx.Client(base_url="http://metabase", transport=httpx.MockTransport(handle))
    provision.log_in(client, "admin-pw", sleep=sleeps.append)
    assert client.headers["X-Metabase-Session"] == "session"
    assert sleeps == [provision.LOGIN_RETRY_SECONDS] * 2


def test_a_login_that_keeps_failing_still_fails() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/session/properties":
            return httpx.Response(200, json={"has-user-setup": True})
        return httpx.Response(401, json={})

    client = httpx.Client(base_url="http://metabase", transport=httpx.MockTransport(handle))
    with pytest.raises(httpx.HTTPStatusError):
        provision.log_in(client, "wrong", sleep=lambda _: None)
