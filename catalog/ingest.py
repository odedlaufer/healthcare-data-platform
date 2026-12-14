"""Run one OpenMetadata ingestion workflow (GOV-7, ADR-016).

Runs inside OpenMetadata's ingestion image (the catalog-ingest service), which brings the
``metadata`` package; this file needs nothing else from it until the workflow starts. The
workflow writes to the catalog as the ingestion bot: the admin logs in (secret
OPENMETADATA_ADMIN_PASSWORD) only to read the bot's token, which stays in this process.

Workflows:

- ``postgres``: the warehouse's structure (schemas, tables, views, columns, comments), read
  as catalog_ingest, a member of catalog_reader, which reads the system catalogs and no row.
- ``dbt``: the dbt project's models, descriptions, tags and lineage, from the manifest of the
  last build (dbt/target, mounted read-only), with its run results when there are any.

Usage (normally through `make catalog-sync`):
    docker compose --profile core --profile openmetadata run --rm catalog-ingest postgres|dbt
"""

import base64
import json
import os
import sys
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hdp_env import secret

SERVICE = "hdp_warehouse"
DATABASE = "healthcare"
INGEST_USER = "catalog_ingest"
ADMIN_EMAIL = "admin@open-metadata.org"
INGESTION_BOT = "ingestion-bot"
DBT_TARGET = Path("/opt/hdp/dbt/target")
# The platform's schemas (PRD 7.1, ADR-002); nothing else in the database is catalogued.
SCHEMAS = (
    "raw_phi",
    "mpi",
    "truth",
    "deid",
    "omop_stage",
    "cdm",
    "vocab",
    "results",
    "marts",
    "census",
    "ops",
    "audit",
)

Fetch = Callable[[str, str, dict[str, Any] | None, str | None], dict[str, Any]]


def catalog_url() -> str:
    return os.environ.get("HDP_OPENMETADATA_URL", "http://openmetadata:8585")


def fetch(method: str, url: str, body: dict[str, Any] | None, token: str | None) -> dict[str, Any]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)  # noqa: S310 (http only)
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"not an http URL: {url}")
    with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 (checked above)
        result: dict[str, Any] = json.loads(response.read())
        return result


def bot_token(admin_password: str, base: str, fetch: Fetch = fetch) -> str:
    """The ingestion bot's JWT, read as the admin."""
    password = base64.b64encode(admin_password.encode()).decode()
    login = fetch(
        "POST", f"{base}/api/v1/users/login", {"email": ADMIN_EMAIL, "password": password}, None
    )
    admin = login["accessToken"]
    bot = fetch("GET", f"{base}/api/v1/bots/name/{INGESTION_BOT}?fields=botUser", None, admin)
    mechanism = fetch(
        "GET", f"{base}/api/v1/users/auth-mechanism/{bot['botUser']['id']}", None, admin
    )
    token = mechanism.get("config", {}).get("JWTToken")
    if not token:
        raise RuntimeError(f"{INGESTION_BOT} has no token")
    return str(token)


def server_config(base: str, token: str) -> dict[str, Any]:
    return {
        "hostPort": f"{base}/api",
        "authProvider": "openmetadata",
        "securityConfig": {"jwtToken": token},
    }


def postgres_workflow(base: str, token: str, password: str) -> dict[str, Any]:
    return {
        "source": {
            "type": "postgres",
            "serviceName": SERVICE,
            "serviceConnection": {
                "config": {
                    "type": "Postgres",
                    "username": INGEST_USER,
                    "authType": {"password": password},
                    "hostPort": f"{os.environ.get('HDP_PG_HOST', 'postgres')}:5432",
                    "database": DATABASE,
                    "ingestAllDatabases": False,
                }
            },
            "sourceConfig": {
                "config": {
                    "type": "DatabaseMetadata",
                    "markDeletedTables": True,
                    "includeTables": True,
                    "includeViews": True,
                    "includeTags": False,
                    "includeStoredProcedures": False,
                    "schemaFilterPattern": {"includes": [f"^{s}$" for s in SCHEMAS]},
                }
            },
        },
        "sink": {"type": "metadata-rest", "config": {}},
        "workflowConfig": {
            "loggerLevel": "INFO",
            "openMetadataServerConfig": server_config(base, token),
        },
    }


def dbt_workflow(base: str, token: str, target: Path | None = None) -> dict[str, Any]:
    target = target or DBT_TARGET
    manifest = target / "manifest.json"
    if not manifest.is_file():
        raise FileNotFoundError(f"no dbt manifest at {manifest}: run make cdm-build first")
    source: dict[str, Any] = {"dbtConfigType": "local", "dbtManifestFilePath": str(manifest)}
    for key, name in (
        ("dbtRunResultsFilePath", "run_results.json"),
        ("dbtCatalogFilePath", "catalog.json"),
    ):
        if (target / name).is_file():
            source[key] = str(target / name)
    return {
        "source": {
            "type": "dbt",
            "serviceName": SERVICE,
            "sourceConfig": {
                "config": {
                    "type": "DBT",
                    "dbtConfigSource": source,
                    "dbtUpdateDescriptions": True,
                    "includeTags": True,
                }
            },
        },
        "sink": {"type": "metadata-rest", "config": {}},
        "workflowConfig": {
            "loggerLevel": "INFO",
            "openMetadataServerConfig": server_config(base, token),
        },
    }


def run(config: dict[str, Any]) -> None:  # pragma: no cover (needs the ingestion image)
    from metadata.workflow.metadata import MetadataWorkflow

    workflow = MetadataWorkflow.create(config)
    workflow.execute()
    workflow.print_status()
    workflow.raise_from_status()
    workflow.stop()


def main(argv: list[str]) -> int:
    if argv not in (["postgres"], ["dbt"]):
        print("usage: python -m catalog.ingest postgres|dbt", file=sys.stderr)
        return 2
    base = catalog_url()
    token = bot_token(secret("OPENMETADATA_ADMIN_PASSWORD"), base)
    if argv == ["dbt"]:
        run(dbt_workflow(base, token))
    else:
        run(postgres_workflow(base, token, secret("CATALOG_INGEST_PASSWORD")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
