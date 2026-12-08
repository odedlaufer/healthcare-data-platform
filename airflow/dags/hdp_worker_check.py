"""Worker check: the platform's code runs on the Airflow worker, with its own interpreter, and
reaches the warehouse and the landing zone (FR-AF1)."""

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import dag

# Set in docker-compose.yml: the platform's virtualenv and its mounted code.
RUN_PLATFORM = 'cd "$HDP_CODE" && "$HDP_PYTHON" -m'


@dag(schedule=None, catchup=False, tags=["smoke"])
def hdp_worker_check() -> None:
    BashOperator(task_id="platform_reachable", bash_command=f"{RUN_PLATFORM} hdp_env.check")


hdp_worker_check()
