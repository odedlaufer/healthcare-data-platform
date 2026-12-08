"""FR-AF1: the worker check imports the pipeline, reaches the warehouse and the landing zone."""

import json
from typing import Any

import psycopg
import pytest

from hdp_env import check


class FakeConn:
    def __enter__(self) -> "FakeConn":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def execute(self, query: str) -> "FakeConn":
        return self

    def fetchone(self) -> tuple[str]:
        return ("healthcare",)


class FakeS3:
    def __init__(self) -> None:
        self.buckets: list[str] = []

    def head_bucket(self, Bucket: str) -> None:  # noqa: N803 - boto3 names
        self.buckets.append(Bucket)


def test_check_reports_what_it_reached(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    s3 = FakeS3()
    connected: list[str] = []
    monkeypatch.setattr(check, "warehouse_dsn", lambda: "postgresql://worker")

    def connect(dsn: str, connect_timeout: int) -> FakeConn:
        connected.append(dsn)
        return FakeConn()

    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr(check, "landing_client", lambda: s3)
    assert check.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report["database"] == "healthcare"
    assert report["landing_bucket"] == "landing"
    assert set(report["packages"]) == {"polars", "psycopg", "httpx", "boto3"}
    assert connected == ["postgresql://worker"]
    assert s3.buckets == ["landing"]


def test_check_fails_when_the_landing_zone_is_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Unreachable:
        def head_bucket(self, Bucket: str) -> None:  # noqa: N803
            raise ConnectionError("seaweedfs:8333 unreachable")

    monkeypatch.setattr(check, "warehouse_dsn", lambda: "postgresql://worker")
    monkeypatch.setattr(psycopg, "connect", lambda dsn, connect_timeout: FakeConn())
    monkeypatch.setattr(check, "landing_client", Unreachable)
    with pytest.raises(ConnectionError):
        check.check()
