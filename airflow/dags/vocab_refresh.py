"""vocab_refresh (FR-AF3, CH-4): a new Athena release, tested beside the live one, then switched.

Triggered by hand, with the release's folder under data/vocab as the ``release`` parameter
(Athena gives no way to fetch a release unattended: the download needs an account). In
order, each step stopping the run when it fails (ohdsi.vocab.refresh, ADR-017):

- load the release into vocab_next, with exact row accounting;
- validate it: no empty or much smaller table, no mapping to a missing concept;
- build the CDM, its tests and the marts against it, beside the live ones (*_next);
- run DQD on that build, then compare old and new: mapping rates and DQ-12;
- switch vocab_next in, in one transaction, keeping vocab_prev for a rollback;
- rebuild the live CDM on the new release, and empty the test schemas.
"""

from datetime import timedelta

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import Param, dag

RUN_PLATFORM = 'cd "$HDP_CODE" && "$HDP_PYTHON" -m'
# The release the platform runs on now; keep in step with VOCAB_DIR in the Makefile (a test
# checks it).
VOCAB_RELEASE = "v5.0_2026-12-09"
RUN = '--run-id "{{ run_id }}" --release "{{ params.release }}"'


def platform(task_id: str, command: str, minutes: int) -> BashOperator:
    return BashOperator(
        task_id=task_id,
        bash_command=f"{RUN_PLATFORM} {command}",
        execution_timeout=timedelta(minutes=minutes),
    )


@dag(
    schedule=None,
    catchup=False,
    max_active_runs=1,
    max_active_tasks=1,
    params={
        "release": Param(
            VOCAB_RELEASE, type="string", description="the release's folder under data/vocab"
        )
    },
    tags=["vocab", "omop"],
)
def vocab_refresh() -> None:
    (
        platform(
            "load_next",
            'ohdsi.vocab.load_vocab "data/vocab/{{ params.release }}" --schema vocab_next',
            60,
        )
        >> platform("validate", f"ohdsi.vocab.refresh validate {RUN}", 15)
        >> platform("prepare", "ohdsi.vocab.refresh prepare", 5)
        >> platform("test_build", "ohdsi.vocab.refresh test-build", 45)
        >> platform("dqd_next", "ohdsi.jobs dqd_next", 90)
        >> platform("compare", f"ohdsi.vocab.refresh compare {RUN}", 10)
        >> platform("switch", f"ohdsi.vocab.refresh switch {RUN}", 15)
        >> platform("cdm_build", "hdp_env.dbt_runner build --full-refresh --exclude tag:dq11", 45)
        >> platform("cleanup", "ohdsi.vocab.refresh cleanup", 5)
    )


vocab_refresh()
