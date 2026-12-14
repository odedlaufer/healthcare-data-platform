"""Catalog ingestion (GOV-7, ADR-016): the workflow reads the platform's schemas as the
catalog's own login and writes as the ingestion bot."""

import base64
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from catalog import ingest


class _Echo(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length)) if length else None
        reply = json.dumps(
            {"path": self.path, "auth": self.headers.get("Authorization"), "body": body}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(reply)

    def do_GET(self) -> None:
        self.do_POST()

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def echo() -> Iterator[str]:
    server = HTTPServer(("127.0.0.1", 0), _Echo)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_fetch_sends_json_and_the_bearer(echo: str) -> None:
    reply = ingest.fetch("POST", f"{echo}/api/x", {"a": 1}, "jwt-1")
    assert reply == {"path": "/api/x", "auth": "Bearer jwt-1", "body": {"a": 1}}
    assert ingest.fetch("GET", f"{echo}/api/y", None, None)["auth"] is None


def test_fetch_refuses_other_schemes() -> None:
    with pytest.raises(ValueError, match="not an http URL"):
        ingest.fetch("GET", "file:///etc/passwd", None, None)


def test_bot_token_logs_in_as_the_admin_then_reads_the_bot() -> None:
    calls: list[tuple[str, str, str | None]] = []

    def fake(
        method: str, url: str, body: dict[str, Any] | None, token: str | None
    ) -> dict[str, Any]:
        calls.append((method, url, token))
        if url.endswith("/users/login"):
            assert body is not None
            assert base64.b64decode(body["password"]).decode() == "pw"
            return {"accessToken": "admin-jwt"}
        if "/bots/name/" in url:
            return {"botUser": {"id": "b1"}}
        return {"config": {"JWTToken": "bot-jwt"}}

    assert ingest.bot_token("pw", "http://om:8585", fetch=fake) == "bot-jwt"
    assert calls[0] == ("POST", "http://om:8585/api/v1/users/login", None)
    assert all(bearer == "admin-jwt" for _, _, bearer in calls[1:])
    assert calls[-1][1] == "http://om:8585/api/v1/users/auth-mechanism/b1"


def test_bot_token_fails_without_a_token() -> None:
    def fake(
        method: str, url: str, body: dict[str, Any] | None, token: str | None
    ) -> dict[str, Any]:
        if url.endswith("/users/login"):
            return {"accessToken": "a"}
        if "/bots/name/" in url:
            return {"botUser": {"id": "b1"}}
        return {"config": {}}

    with pytest.raises(RuntimeError, match="no token"):
        ingest.bot_token("pw", "http://om:8585", fetch=fake)


def test_postgres_workflow_reads_the_platform_schemas_as_catalog_ingest() -> None:
    config = ingest.postgres_workflow("http://om:8585", "bot-jwt", "pw")
    source = config["source"]
    connection = source["serviceConnection"]["config"]
    assert source["serviceName"] == ingest.SERVICE
    assert connection["username"] == "catalog_ingest"
    assert connection["database"] == "healthcare"
    assert connection["ingestAllDatabases"] is False
    includes = source["sourceConfig"]["config"]["schemaFilterPattern"]["includes"]
    assert includes == [f"^{schema}$" for schema in ingest.SCHEMAS]
    assert {"raw_phi", "deid", "cdm", "marts"} <= set(ingest.SCHEMAS)
    server = config["workflowConfig"]["openMetadataServerConfig"]
    assert server == {
        "hostPort": "http://om:8585/api",
        "authProvider": "openmetadata",
        "securityConfig": {"jwtToken": "bot-jwt"},
    }


def test_dbt_workflow_reads_the_manifest_and_the_results_it_finds(tmp_path: Path) -> None:
    (tmp_path / "manifest.json").write_text("{}")
    config = ingest.dbt_workflow("http://om:8585", "bot-jwt", tmp_path)
    source = config["source"]["sourceConfig"]["config"]["dbtConfigSource"]
    assert source == {
        "dbtConfigType": "local",
        "dbtManifestFilePath": str(tmp_path / "manifest.json"),
    }
    assert config["source"]["serviceName"] == ingest.SERVICE
    (tmp_path / "run_results.json").write_text("{}")
    (tmp_path / "catalog.json").write_text("{}")
    source = ingest.dbt_workflow("http://om:8585", "bot-jwt", tmp_path)["source"]
    paths = source["sourceConfig"]["config"]["dbtConfigSource"]
    assert paths["dbtRunResultsFilePath"] == str(tmp_path / "run_results.json")
    assert paths["dbtCatalogFilePath"] == str(tmp_path / "catalog.json")


def test_dbt_workflow_needs_a_manifest(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="make cdm-build"):
        ingest.dbt_workflow("http://om:8585", "bot-jwt", tmp_path)


def test_main_runs_the_dbt_workflow(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "manifest.json").write_text("{}")
    monkeypatch.setattr(ingest, "DBT_TARGET", tmp_path)
    monkeypatch.setattr(ingest, "secret", lambda name: "admin-pw")
    monkeypatch.setattr(ingest, "bot_token", lambda password, base: "jwt")
    ran: list[dict[str, Any]] = []
    monkeypatch.setattr(ingest, "run", ran.append)
    assert ingest.main(["dbt"]) == 0
    assert ran[0]["source"]["type"] == "dbt"


def test_main_rejects_an_unknown_workflow(capsys: pytest.CaptureFixture[str]) -> None:
    assert ingest.main(["mysql"]) == 2
    assert "usage" in capsys.readouterr().err


def test_main_runs_the_postgres_workflow(monkeypatch: pytest.MonkeyPatch) -> None:
    secrets = {"OPENMETADATA_ADMIN_PASSWORD": "admin-pw", "CATALOG_INGEST_PASSWORD": "ingest-pw"}
    monkeypatch.setattr(ingest, "secret", secrets.__getitem__)
    monkeypatch.setattr(ingest, "bot_token", lambda password, base: f"token-for-{password}")
    ran: list[dict[str, Any]] = []
    monkeypatch.setattr(ingest, "run", ran.append)
    assert ingest.main(["postgres"]) == 0
    connection = ran[0]["source"]["serviceConnection"]["config"]
    assert connection["authType"] == {"password": "ingest-pw"}
    jwt = ran[0]["workflowConfig"]["openMetadataServerConfig"]["securityConfig"]["jwtToken"]
    assert jwt == "token-for-admin-pw"
