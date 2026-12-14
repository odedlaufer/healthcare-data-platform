"""Run DQD or Achilles on the OHDSI job service and wait for it (ADR-012): the Airflow side of
FR-CDM7 and FR-CDM8.

The service (ohdsi/r/jobs.R, Compose service ohdsi-jobs) runs the R container's task and
answers when it has finished; this waits for the service to be up, sends the request with the
token from the secret OHDSI_JOB_TOKEN, and exits non-zero unless the task succeeded.

Usage (normally from the mpi_deid_omop DAG):
    python -m ohdsi.jobs dqd|dqd_next|achilles
"""

import argparse
import json
import os
import sys
import time
from collections.abc import Callable

import httpx

from hdp_env import secret

TASKS = ("dqd", "dqd_next", "achilles")
DEFAULT_URL = "http://ohdsi-jobs:8787"
READY_TIMEOUT_SECONDS = 120.0
READY_POLL_SECONDS = 5.0
RUN_TIMEOUT_SECONDS = 2 * 60 * 60.0


def service_url() -> str:
    return os.environ.get("HDP_OHDSI_URL", DEFAULT_URL)


def wait_until_ready(
    client: httpx.Client,
    timeout: float = READY_TIMEOUT_SECONDS,
    poll: float = READY_POLL_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Poll /health until the service answers; it is busy (or still starting) otherwise."""
    waited = 0.0
    while True:
        try:
            if client.get("/health", timeout=poll).status_code == 200:
                return
        except httpx.TransportError:
            pass
        if waited >= timeout:
            raise TimeoutError(f"the OHDSI job service did not answer within {timeout:.0f} s")
        sleep(poll)
        waited += poll


def run_task(client: httpx.Client, task: str, token: str) -> tuple[int, dict[str, object]]:
    """Run ``task`` to completion; the response's status and JSON body."""
    response = client.post(
        f"/run/{task}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=RUN_TIMEOUT_SECONDS,
    )
    try:
        body = response.json()
    except ValueError:
        body = {"error": response.text[:200]}
    return response.status_code, body if isinstance(body, dict) else {"body": body}


def main(argv: list[str] | None = None, client: httpx.Client | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("task", choices=TASKS)
    args = parser.parse_args(argv)
    with client or httpx.Client(base_url=service_url()) as http:
        wait_until_ready(http)
        status, body = run_task(http, args.task, secret("OHDSI_JOB_TOKEN"))
    print(json.dumps({"status": status, **body}))
    return 0 if status == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
