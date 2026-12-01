"""FR-ING1: Bulk Data export lands every output file, counted and checksummed, run by run."""

import gzip
import hashlib
import json
from typing import Any, cast

import httpx
import pytest

from ingest.bulk_export import (
    export_to_landing,
    kick_off,
    land_output,
    run_id,
    wait_for_manifest,
)

BASE_URL = "http://hapi.test/fhir/"
STATUS_URL = "http://hapi.test/fhir/$export-poll-status?_jobId=job-1"
TRANSACTION_TIME = "2026-12-01T07:43:01.364+00:00"
FILES = {
    "Binary/p1": b'{"resourceType":"Patient","id":"a"}\n{"resourceType":"Patient","id":"b"}\n',
    "Binary/o1": b'{"resourceType":"Observation","id":"1"}\n',
    # No newline after the last line: it must still be counted.
    "Binary/o2": b'{"resourceType":"Observation","id":"2"}\n'
    b'{"resourceType":"Observation","id":"3"}',
}


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, dict[str, Any]] = {}
        self.order: list[str] = []

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        self.objects[kwargs["Key"]] = kwargs
        self.order.append(kwargs["Key"])
        return {}


class FakeHapi:
    """Answers kick-off, polling (busy once, then the manifest), downloads and job deletion."""

    def __init__(self, errors: list[dict[str, str]] | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.polls = 0
        self.errors = errors or []

    def manifest(self) -> dict[str, Any]:
        outputs = [
            {"type": "Patient", "url": f"{BASE_URL}Binary/p1"},
            {"type": "Observation", "url": f"{BASE_URL}Binary/o1"},
            {"type": "Observation", "url": f"{BASE_URL}Binary/o2"},
        ]
        return {
            "transactionTime": TRANSACTION_TIME,
            "request": f"{BASE_URL}$export?_type=Patient,Observation",
            "output": outputs,
            "error": self.errors,
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path.removeprefix("/fhir/")
        if path == "$export":
            return httpx.Response(202, headers={"Content-Location": STATUS_URL})
        if path == "$export-poll-status":
            if request.method == "DELETE":
                return httpx.Response(404)
            self.polls += 1
            if self.polls == 1:
                return httpx.Response(202, headers={"Retry-After": "3", "X-Progress": "running"})
            return httpx.Response(200, json=self.manifest())
        return httpx.Response(200, content=FILES[path])

    def client(self) -> httpx.Client:
        return httpx.Client(base_url=BASE_URL, transport=httpx.MockTransport(self.handler))


@pytest.mark.parametrize(
    ("transaction_time", "expected"),
    [
        (TRANSACTION_TIME, "20261201T074301Z"),
        ("2026-12-01T09:43:01+02:00", "20261201T074301Z"),
        ("2026-12-01T07:43:01Z", "20261201T074301Z"),
    ],
)
def test_run_id_is_utc(transaction_time: str, expected: str) -> None:
    assert run_id(transaction_time) == expected


def test_kick_off_sends_types_and_since() -> None:
    hapi = FakeHapi()
    with hapi.client() as client:
        assert (
            kick_off(client, ["Patient", "Observation"], since="2026-11-01T00:00:00Z") == STATUS_URL
        )
    params = hapi.requests[0].url.params
    assert params["_type"] == "Patient,Observation"
    assert params["_since"] == "2026-11-01T00:00:00Z"
    assert hapi.requests[0].headers["Prefer"] == "respond-async"


def test_kick_off_failure_is_raised() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(400, text="bad _type"))
    with (
        httpx.Client(base_url=BASE_URL, transport=transport) as client,
        pytest.raises(RuntimeError, match="kick-off failed: HTTP 400"),
    ):
        kick_off(client, ["Nope"])


def test_polls_until_ready_honouring_retry_after() -> None:
    hapi = FakeHapi()
    waits: list[float] = []
    with hapi.client() as client:
        manifest = wait_for_manifest(client, STATUS_URL, sleep=waits.append)
    assert manifest["transactionTime"] == TRANSACTION_TIME
    assert waits == [3.0]


def test_polling_failure_and_timeout_are_raised() -> None:
    failing = httpx.MockTransport(lambda request: httpx.Response(500, text="job failed"))
    with (
        httpx.Client(base_url=BASE_URL, transport=failing) as client,
        pytest.raises(RuntimeError, match="export failed: HTTP 500"),
    ):
        wait_for_manifest(client, STATUS_URL, sleep=lambda _: None)
    busy = httpx.MockTransport(lambda request: httpx.Response(202))
    with (
        httpx.Client(base_url=BASE_URL, transport=busy) as client,
        pytest.raises(TimeoutError),
    ):
        wait_for_manifest(client, STATUS_URL, timeout_seconds=0, sleep=lambda _: None)


def test_land_output_counts_lines_and_stores_gzip(tmp_path: Any) -> None:
    hapi, s3 = FakeHapi(), FakeS3()
    output = {"type": "Observation", "url": f"{BASE_URL}Binary/o2"}
    with hapi.client() as client:
        landed = land_output(client, cast(Any, s3), output, "a/b/00001.ndjson.gz", tmp_path)
    stored = s3.objects["a/b/00001.ndjson.gz"]
    assert landed.lines == 2
    assert gzip.decompress(stored["Body"]) == FILES["Binary/o2"]
    assert landed.sha256 == hashlib.sha256(stored["Body"]).hexdigest()
    assert stored["Metadata"] == {
        "sha256": landed.sha256,
        "lines": "2",
        "resource-type": "Observation",
    }
    assert list(tmp_path.iterdir()) == []


def test_export_lands_every_file_then_manifest_then_success() -> None:
    hapi, s3 = FakeHapi(), FakeS3()
    with hapi.client() as client:
        summary = export_to_landing(
            client,
            cast(Any, s3),
            "hospital_a",
            ["Patient", "Observation"],
            workers=1,
            sleep=lambda _: None,
        )
    prefix = "hospital_a/bulk/20261201T074301Z/"
    assert s3.order == [
        f"{prefix}Patient/00001.ndjson.gz",
        f"{prefix}Observation/00001.ndjson.gz",
        f"{prefix}Observation/00002.ndjson.gz",
        f"{prefix}manifest.json",
        f"{prefix}_SUCCESS",
    ]
    record = json.loads(s3.objects[f"{prefix}manifest.json"]["Body"])
    assert record["lines_by_type"] == {"Observation": 3, "Patient": 2}
    assert record["transaction_time"] == TRANSACTION_TIME
    assert summary["files"] == 3
    assert summary["lines"] == 5
    assert summary["prefix"] == f"s3://landing/{prefix}"
    assert hapi.requests[-1].method == "DELETE"


def test_server_error_files_fail_the_run_before_landing() -> None:
    hapi, s3 = (
        FakeHapi(errors=[{"type": "OperationOutcome", "url": f"{BASE_URL}Binary/e1"}]),
        FakeS3(),
    )
    with hapi.client() as client, pytest.raises(RuntimeError, match="1 error file"):
        export_to_landing(client, cast(Any, s3), "hospital_a", sleep=lambda _: None)
    assert s3.order == []
