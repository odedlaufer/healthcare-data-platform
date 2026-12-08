"""Check that the Airflow worker can run the platform's code (FR-AF1).

Run with the worker's own interpreter from the mounted code, as the hdp_worker_check DAG does:
    cd /opt/hdp && /opt/hdp-venv/bin/python -m hdp_env.check
It imports the pipeline's modules, connects to the warehouse and opens the landing bucket, then
prints what it found as JSON. Any failure exits non-zero, which fails the task.
"""

import importlib
import json
import sys
from importlib.metadata import version

import psycopg

from hdp_env import warehouse_dsn
from ingest.landing import BUCKET, landing_client

MODULES = ("ingest.bulk_export", "ingest.validate", "ingest.raw_load", "ingest.clinic_b")
PACKAGES = ("polars", "psycopg", "httpx", "boto3")


def check() -> dict[str, object]:
    for module in MODULES:
        importlib.import_module(module)
    with psycopg.connect(warehouse_dsn(), connect_timeout=10) as conn:
        row = conn.execute("SELECT current_database()").fetchone()
    landing_client().head_bucket(Bucket=BUCKET)
    return {
        "python": sys.version.split()[0],
        "packages": {name: version(name) for name in PACKAGES},
        "modules": list(MODULES),
        "database": row[0] if row else None,
        "landing_bucket": BUCKET,
    }


def main() -> int:
    print(json.dumps(check(), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
