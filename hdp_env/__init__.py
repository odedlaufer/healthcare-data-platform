"""Read local secrets for host-side tools and tests (SEC-1).

Secrets live only in the repo's ``.env`` (created by ``make secrets``). A value set in the
process environment wins, so CI or a shell can override any of them.
"""

import os
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def secret(name: str, env_file: Path = ENV_FILE) -> str:
    """Return the secret ``name`` from the environment, else from ``env_file``."""
    value = os.environ.get(name)
    if value:
        return value
    if env_file.is_file():
        value = _read_env_file(env_file).get(name)
        if value:
            return value
    raise KeyError(f"secret {name} is not set: run `make secrets` to create {env_file.name}")
