"""Metabase provisioning (FR-ADT5): first start creates the admin; every run finds what
exists by name, so running it again changes nothing but the questions' SQL."""

import json
import re
from typing import Any

import httpx

from metabase import provision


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
        self.dashcards: list[dict[str, Any]] = []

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
            self.dashcards = body.get("dashcards", self.dashcards)
            return httpx.Response(200, json=item)
        return httpx.Response(404)


def _run(fake: FakeMetabase) -> dict[str, Any]:
    client = httpx.Client(base_url="http://metabase", transport=httpx.MockTransport(fake.handle))
    return provision.provision(client, "admin-pw", "census-pw")


def test_first_start_creates_the_admin_source_questions_and_dashboard() -> None:
    fake = FakeMetabase()
    result = _run(fake)
    assert ("POST", "/api/setup") in fake.calls
    source = fake.objects["database"][0]
    assert source["details"]["user"] == "census_dashboard"
    assert source["details"]["password"] == "census-pw"  # noqa: S105 - the test value
    assert source["details"]["schema-filters-patterns"] == "census"
    assert [c["name"] for c in fake.objects["card"]] == [q.name for q in provision.QUESTIONS]
    assert [d["card_id"] for d in fake.dashcards] == result["questions"]
    assert result["dashboard"].endswith("/dashboard/1")


def test_running_again_creates_nothing_new() -> None:
    fake = FakeMetabase()
    _run(fake)
    fake.calls.clear()
    _run(fake)
    assert ("POST", "/api/setup") not in fake.calls
    assert not [call for call in fake.calls if call[0] == "POST" and call[1] != "/api/session"]
    assert len(fake.objects["card"]) == len(provision.QUESTIONS)


def test_every_question_reads_only_the_census_count_views() -> None:
    for question in provision.QUESTIONS:
        tables = set(re.findall(r"\b[a-z_]+\.[a-z_]+\b", question.sql))
        assert tables <= {"census.census_by_unit", "census.census_by_hour"}, question.name
