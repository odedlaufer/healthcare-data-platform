"""Read secrets and service endpoints for host-side tools, tests and the Airflow worker (SEC-1).

Secrets live only in the repo's ``.env`` (created by ``make secrets``). Containers get them as
Docker secret files under ``/run/secrets`` (named in lower case, ``postgres_password``), never
as environment values. A value set in the process environment wins, so CI or a shell can
override any of them.

Endpoints default to the local stack's published ports, for tools run on the host. The Airflow
worker sets ``HDP_PG_HOST``, ``HDP_PG_PORT``, ``HDP_S3_ENDPOINT`` and ``HDP_FHIR_URL`` to reach
the same services by their names on the Compose network. They are addresses, not secrets.
"""

import os
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
SECRETS_DIR = Path("/run/secrets")


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def secret(name: str, env_file: Path = ENV_FILE, secrets_dir: Path | None = None) -> str:
    """Return the secret ``name`` from the environment, else from its Docker secret file, else
    from ``env_file``."""
    value = os.environ.get(name)
    if value:
        return value
    directory = secrets_dir or Path(os.environ.get("HDP_SECRETS_DIR", str(SECRETS_DIR)))
    secret_file = directory / name.lower()
    if secret_file.is_file():
        value = secret_file.read_text().strip()
        if value:
            return value
    if env_file.is_file():
        value = _read_env_file(env_file).get(name)
        if value:
            return value
    raise KeyError(f"secret {name} is not set: run `make secrets` to create {env_file.name}")


def warehouse_dsn(env_file: Path = ENV_FILE) -> str:
    """Connection string for the platform warehouse: ``HDP_DATABASE_URL`` if set, otherwise
    the admin login on ``HDP_PG_HOST``:``HDP_PG_PORT`` (default: the local stack's port)."""
    url = os.environ.get("HDP_DATABASE_URL")
    if url:
        return url
    password = secret("POSTGRES_PASSWORD", env_file)
    host = os.environ.get("HDP_PG_HOST", "127.0.0.1")
    port = os.environ.get("HDP_PG_PORT", "45432")
    return f"postgresql://hdp_admin:{password}@{host}:{port}/healthcare"


def landing_endpoint() -> str:
    """The landing zone's S3 endpoint: ``HDP_S3_ENDPOINT``, default the local stack's port."""
    return os.environ.get("HDP_S3_ENDPOINT", "http://127.0.0.1:48333")


def fhir_url() -> str:
    """Hospital A's FHIR base URL: ``HDP_FHIR_URL``, default the local HAPI port."""
    return os.environ.get("HDP_FHIR_URL", "http://127.0.0.1:48090/fhir")
