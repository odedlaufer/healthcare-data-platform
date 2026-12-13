"""audit_load (GOV-5, GOV-6): the day's Postgres audit log into audit.events, with alerts.

Reads the JSON log lines added since the last load (audit.load) and raises an alert for each
access that breaks a rule: identified data outside the steward role, a DAG run or a platform
tool; refused access; failed logins. Daily, as GOV-5 asks; `make audit-load` runs it now.
"""

from datetime import datetime, timedelta

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import dag

RUN_PLATFORM = 'cd "$HDP_CODE" && "$HDP_PYTHON" -m'


@dag(
    schedule="@daily",
    start_date=datetime(2026, 12, 1),
    catchup=False,
    max_active_runs=1,
    tags=["governance", "audit"],
)
def audit_load() -> None:
    BashOperator(
        task_id="load",
        bash_command=f"{RUN_PLATFORM} audit.load",
        execution_timeout=timedelta(minutes=30),
    )


audit_load()
