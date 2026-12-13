"""The Airflow side of the OHDSI job service (ADR-012): it waits for the service, sends the
token, and fails unless the task succeeded."""

import json

import httpx
import pytest

from ohdsi import jobs

TOKEN = "test-token"  # noqa: S105 - a test value, not a secret


def _client(handler: httpx.MockTransport) -> httpx.Client:
    return httpx.Client(base_url="http://ohdsi-jobs:8787", transport=handler)


def _service(status: int, seen: list[httpx.Request]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(
            status, json={"task": "dqd", "exit_status": 0 if status == 200 else 1}
        )

    return httpx.MockTransport(handle)


@pytest.fixture(autouse=True)
def _token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OHDSI_JOB_TOKEN", TOKEN)


def test_a_task_that_succeeds_exits_zero_and_sends_the_token(
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: list[httpx.Request] = []
    assert jobs.main(["dqd"], _client(_service(200, seen))) == 0
    run = seen[-1]
    assert (run.method, run.url.path) == ("POST", "/run/dqd")
    assert run.headers["Authorization"] == f"Bearer {TOKEN}"
    assert json.loads(capsys.readouterr().out) == {"status": 200, "task": "dqd", "exit_status": 0}


@pytest.mark.parametrize("status", [401, 404, 500])
def test_a_task_that_fails_exits_one(status: int) -> None:
    assert jobs.main(["achilles"], _client(_service(status, []))) == 1


def test_an_unknown_task_is_refused_before_any_request() -> None:
    seen: list[httpx.Request] = []
    with pytest.raises(SystemExit):
        jobs.main(["drop-tables"], _client(_service(200, seen)))
    assert seen == []


def test_waits_for_the_service_to_answer() -> None:
    answers: list[httpx.ConnectError | httpx.Response] = [
        httpx.ConnectError("starting"),
        httpx.Response(503),
        httpx.Response(200),
    ]

    def handle(request: httpx.Request) -> httpx.Response:
        answer = answers.pop(0)
        if isinstance(answer, httpx.ConnectError):
            raise answer
        return answer

    sleeps: list[float] = []
    jobs.wait_until_ready(_client(httpx.MockTransport(handle)), sleep=sleeps.append)
    assert sleeps == [jobs.READY_POLL_SECONDS] * 2


def test_gives_up_when_the_service_never_answers() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(TimeoutError):
        jobs.wait_until_ready(
            _client(httpx.MockTransport(handle)), timeout=10, poll=5, sleep=lambda _: None
        )
