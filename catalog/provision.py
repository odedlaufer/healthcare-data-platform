"""Make OpenMetadata ready for the platform (GOV-7, ADR-016).

- Waits until the server answers.
- Replaces the admin's first-start password with OPENMETADATA_ADMIN_PASSWORD from .env, the
  first time it runs; later runs log in with it.
- Checks that the ingestion bot, whose token the ingestion runs use, is in place.

Idempotent. Prints the server version and the catalog's address; never a password or token.

Usage (normally through `make catalog-up`):
    uv run python -m catalog.provision
"""

import base64
import json
import os
import sys
import time
from collections.abc import Callable
from typing import Any

import httpx

from hdp_env import secret

ADMIN_EMAIL = "admin@open-metadata.org"
ADMIN_NAME = "admin"
# OpenMetadata's documented first-start password; replaced on the first run.
FIRST_START_PASSWORD = "admin"  # noqa: S105 (public, and replaced)
INGESTION_BOT = "ingestion-bot"
READY_TIMEOUT_SECONDS = 300.0
LOGIN_ATTEMPTS = 12
LOGIN_RETRY_SECONDS = 5.0


def catalog_url() -> str:
    return os.environ.get("HDP_OPENMETADATA_URL", "http://127.0.0.1:48585")


def wait_until_ready(
    client: httpx.Client,
    timeout: float = READY_TIMEOUT_SECONDS,
    poll: float = 5.0,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Return the server's version once it answers."""
    waited = 0.0
    while True:
        try:
            response = client.get("/api/v1/system/version", timeout=poll)
            if response.status_code == 200:
                return str(response.json().get("version", ""))
        except (httpx.TransportError, ValueError):
            pass
        if waited >= timeout:
            raise TimeoutError(f"OpenMetadata did not answer within {timeout:.0f} s")
        sleep(poll)
        waited += poll


def _login(client: httpx.Client, password: str, sleep: Callable[[float], None]) -> httpx.Response:
    """One login, retried while the server is still starting (a 5xx)."""
    body = {"email": ADMIN_EMAIL, "password": base64.b64encode(password.encode()).decode()}
    response = client.post("/api/v1/users/login", json=body)
    for _ in range(LOGIN_ATTEMPTS - 1):
        if response.status_code < 500:
            break
        sleep(LOGIN_RETRY_SECONDS)
        response = client.post("/api/v1/users/login", json=body)
    return response


def _use(client: httpx.Client, response: httpx.Response) -> None:
    response.raise_for_status()
    client.headers["Authorization"] = f"Bearer {response.json()['accessToken']}"


def log_in(
    client: httpx.Client, password: str, sleep: Callable[[float], None] = time.sleep
) -> bool:
    """Log in as the admin; the token goes on every request. Return True when this run
    replaced the first-start password with ``password``."""
    response = _login(client, password, sleep)
    if response.status_code not in (400, 401):
        _use(client, response)
        return False
    first = _login(client, FIRST_START_PASSWORD, sleep)
    if first.status_code in (400, 401):
        # Neither password works: report the refusal of the one that should.
        response.raise_for_status()
    _use(client, first)
    client.put(
        "/api/v1/users/changePassword",
        json={
            "username": ADMIN_NAME,
            "oldPassword": FIRST_START_PASSWORD,
            "newPassword": password,
            "confirmPassword": password,
            "requestType": "SELF",
        },
    ).raise_for_status()
    _use(client, _login(client, password, sleep))
    return True


def bot_token(client: httpx.Client, bot: str = INGESTION_BOT) -> str:
    """The bot's JWT, as the admin."""
    response = client.get(f"/api/v1/bots/name/{bot}", params={"fields": "botUser"})
    response.raise_for_status()
    user_id = response.json()["botUser"]["id"]
    response = client.get(f"/api/v1/users/auth-mechanism/{user_id}")
    response.raise_for_status()
    token = response.json().get("config", {}).get("JWTToken")
    if not token:
        raise RuntimeError(f"{bot} has no token")
    return str(token)


def provision(client: httpx.Client, admin_password: str) -> dict[str, Any]:
    version = wait_until_ready(client)
    rotated = log_in(client, admin_password)
    bot_token(client)
    return {
        "version": version,
        "admin_password_replaced_now": rotated,
        "ingestion_bot": "ready",
        "url": catalog_url(),
    }


def main() -> int:
    with httpx.Client(base_url=catalog_url(), timeout=60) as client:
        result = provision(client, secret("OPENMETADATA_ADMIN_PASSWORD"))
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
