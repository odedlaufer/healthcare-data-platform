"""Run dbt against the warehouse with the platform's credentials (FR-CDM2).

dbt reads its connection from the environment (dbt/profiles.yml); this sets those variables
from the same place every other tool reads them (``hdp_env.warehouse_dsn``: the secrets, or
``HDP_DATABASE_URL``, and ``HDP_PG_HOST``/``HDP_PG_PORT``), only inside this process, then
runs dbt in-process on the project in dbt/. The password never appears on a command line.

Usage (normally through `make cdm-build`):
    uv run python -m hdp_env.dbt_runner build [dbt arguments...]
"""

import os
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

from hdp_env import warehouse_dsn

DBT_DIR = Path(__file__).resolve().parents[1] / "dbt"


def dbt_env(dsn: str) -> dict[str, str]:
    """The variables dbt/profiles.yml reads, from a postgresql:// connection string."""
    url = urlsplit(dsn)
    if url.scheme not in ("postgresql", "postgres") or not url.hostname or not url.username:
        raise ValueError("expected postgresql://user:password@host:port/dbname")
    return {
        "HDP_DBT_HOST": url.hostname,
        "HDP_DBT_PORT": str(url.port or 5432),
        "HDP_DBT_USER": unquote(url.username),
        "HDP_DBT_PASSWORD": unquote(url.password or ""),
        "HDP_DBT_DBNAME": url.path.lstrip("/") or "healthcare",
    }


def dbt_args(argv: list[str]) -> list[str]:
    if not argv:
        raise SystemExit("usage: python -m hdp_env.dbt_runner <dbt command> [arguments...]")
    return [*argv, "--project-dir", str(DBT_DIR), "--profiles-dir", str(DBT_DIR)]


def main(argv: list[str] | None = None, dsn: str | None = None) -> int:
    from dbt.cli.main import dbtRunner

    args = dbt_args(list(sys.argv[1:] if argv is None else argv))
    os.environ.update(dbt_env(dsn or warehouse_dsn()))
    result = dbtRunner().invoke(args)
    return 0 if result.success else 1


if __name__ == "__main__":
    sys.exit(main())
