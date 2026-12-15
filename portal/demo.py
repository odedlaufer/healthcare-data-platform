"""Checks ``make demo`` makes before and while it builds a small platform from empty.

- ``check-empty``: the warehouse and Hospital A's FHIR server hold no patients. The demo adds
  its patients to whatever is there, so on a platform that already has data it would mix two
  populations; it stops instead and says how to run it beside the existing one.
- ``vocab-empty``: exits 0 when no vocabulary is loaded, so the demo loads the small test
  vocabulary only then and never mixes it with an Athena release.

Usage (normally through ``make demo``):
    uv run python -m portal.demo check-empty | vocab-empty
"""

import argparse
import sys
from collections.abc import Callable
from typing import Any

import httpx
import psycopg

from hdp_env import fhir_url, warehouse_dsn

ALREADY_USED = (
    "make demo builds a fresh 200-patient platform, but this one already holds {what}. "
    "Run make portal to see it. To run the demo beside it: stop this stack (make down keeps "
    "its data), clone the repository into another folder, and there run "
    "COMPOSE_PROJECT_NAME=hdp-demo make up demo."
)


def warehouse_patients(dsn: str) -> int:
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            "SELECT (SELECT count(*) FROM raw_phi.fhir_patient)"
            " + (SELECT count(*) FROM raw_phi.clinic_b_patient)"
        ).fetchone()
    return int(row[0]) if row else 0


def fhir_patients(base: str, get: Callable[..., Any] = httpx.get) -> int:
    response = get(f"{base}/Patient", params={"_summary": "count"}, timeout=30)
    response.raise_for_status()
    return int(response.json().get("total", 0))


def check_empty(warehouse: int, fhir: int) -> str | None:
    """Why the demo must not run here, or None when the platform is empty."""
    held = []
    if warehouse:
        held.append(f"{warehouse:,} patients in the warehouse")
    if fhir:
        held.append(f"{fhir:,} patients in Hospital A's FHIR server")
    return ALREADY_USED.format(what=" and ".join(held)) if held else None


def vocabulary_concepts(dsn: str) -> int:
    with psycopg.connect(dsn) as conn:
        row = conn.execute("SELECT count(*) FROM vocab.concept").fetchone()
    return int(row[0]) if row else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("check", choices=["check-empty", "vocab-empty"])
    args = parser.parse_args(argv)
    if args.check == "vocab-empty":
        return 0 if vocabulary_concepts(warehouse_dsn()) == 0 else 1
    reason = check_empty(warehouse_patients(warehouse_dsn()), fhir_patients(fhir_url()))
    if reason:
        print(reason, file=sys.stderr)
        return 1
    print("empty: building the demo platform")
    return 0


if __name__ == "__main__":
    sys.exit(main())
