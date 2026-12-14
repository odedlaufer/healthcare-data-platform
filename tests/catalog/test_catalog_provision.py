"""Catalog provisioning (GOV-7, ADR-016): the first run replaces the admin's first-start
password, later runs log in with the platform's; the ingestion bot's token is checked but
never shown."""

import base64
import json
from typing import Any

import httpx
import pytest

from catalog import provision

ADMIN_PW = "Hdp@not-a-real-one"


class FakeCatalog:
    """Just enough of OpenMetadata's API, in memory."""

    def __init__(self, current: str = provision.FIRST_START_PASSWORD, starting: int = 0) -> None:
        self.current = current
        self.starting = starting
        self.calls: list[tuple[str, str]] = []
        self.jwt = "bot-jwt"

    def handle(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        self.calls.append((method, path))
        body = json.loads(request.content) if request.content else {}
        if path == "/api/v1/system/version":
            return httpx.Response(200, json={"version": "2.1.1"})
        if path == "/api/v1/users/login":
            if self.starting:
                self.starting -= 1
                return httpx.Response(503)
            given = base64.b64decode(body["password"]).decode()
            if body["email"] != provision.ADMIN_EMAIL or given != self.current:
                return httpx.Response(401, json={"message": "invalid username or password"})
            return httpx.Response(200, json={"accessToken": f"admin:{given}"})
        if not request.headers.get("Authorization", "").startswith("Bearer admin:"):
            return httpx.Response(401)
        if path == "/api/v1/users/changePassword" and method == "PUT":
            assert body["oldPassword"] == self.current
            assert body["newPassword"] == body["confirmPassword"]
            self.current = body["newPassword"]
            return httpx.Response(200, json={})
        if path == f"/api/v1/bots/name/{provision.INGESTION_BOT}":
            return httpx.Response(200, json={"botUser": {"id": "bot-1"}})
        if path == "/api/v1/users/auth-mechanism/bot-1":
            return httpx.Response(200, json={"config": {"JWTToken": self.jwt}})
        return httpx.Response(404)


def _client(fake: FakeCatalog) -> httpx.Client:
    return httpx.Client(base_url="http://catalog", transport=httpx.MockTransport(fake.handle))


def test_first_run_replaces_the_first_start_password() -> None:
    fake = FakeCatalog()
    result = provision.provision(_client(fake), ADMIN_PW)
    assert fake.current == ADMIN_PW
    assert result["admin_password_replaced_now"] is True
    assert result["version"] == "2.1.1"
    assert ("PUT", "/api/v1/users/changePassword") in fake.calls


def test_later_runs_log_in_with_the_platform_password() -> None:
    fake = FakeCatalog(current=ADMIN_PW)
    result = provision.provision(_client(fake), ADMIN_PW)
    assert result["admin_password_replaced_now"] is False
    assert ("PUT", "/api/v1/users/changePassword") not in fake.calls
    assert fake.calls.count(("POST", "/api/v1/users/login")) == 1


def test_a_wrong_password_is_refused_not_replaced() -> None:
    fake = FakeCatalog(current="someone-else")
    with pytest.raises(httpx.HTTPStatusError):
        provision.log_in(_client(fake), ADMIN_PW)
    assert fake.current == "someone-else"


def test_login_waits_while_the_server_starts() -> None:
    fake = FakeCatalog(current=ADMIN_PW, starting=2)
    waits: list[float] = []
    assert provision.log_in(_client(fake), ADMIN_PW, sleep=waits.append) is False
    assert waits == [provision.LOGIN_RETRY_SECONDS] * 2


def test_the_result_holds_no_token_or_password() -> None:
    fake = FakeCatalog(current=ADMIN_PW)
    result: dict[str, Any] = provision.provision(_client(fake), ADMIN_PW)
    text = json.dumps(result)
    assert fake.jwt not in text
    assert ADMIN_PW not in text


def test_a_bot_without_a_token_fails() -> None:
    fake = FakeCatalog(current=ADMIN_PW)
    fake.jwt = ""
    client = _client(fake)
    provision.log_in(client, ADMIN_PW)
    with pytest.raises(RuntimeError, match="no token"):
        provision.bot_token(client)


def test_wait_until_ready_gives_up() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = httpx.Client(base_url="http://catalog", transport=httpx.MockTransport(refuse))
    waits: list[float] = []
    with pytest.raises(TimeoutError):
        provision.wait_until_ready(client, timeout=10, poll=5, sleep=waits.append)
    assert waits == [5, 5]


def test_login_gives_up_after_its_attempts() -> None:
    fake = FakeCatalog(current=ADMIN_PW, starting=provision.LOGIN_ATTEMPTS * 2)
    waits: list[float] = []
    with pytest.raises(httpx.HTTPStatusError):
        provision.log_in(_client(fake), ADMIN_PW, sleep=waits.append)
    assert len(waits) == provision.LOGIN_ATTEMPTS - 1


def test_main_prints_the_result(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[str] = []

    def fake_provision(client: httpx.Client, admin_password: str) -> dict[str, Any]:
        seen.append(admin_password)
        return {"version": "2.1.1"}

    monkeypatch.setattr(provision, "secret", lambda name: f"value-of-{name}")
    monkeypatch.setattr(provision, "provision", fake_provision)
    assert provision.main() == 0
    assert seen == ["value-of-OPENMETADATA_ADMIN_PASSWORD"]
    assert json.loads(capsys.readouterr().out) == {"version": "2.1.1"}
