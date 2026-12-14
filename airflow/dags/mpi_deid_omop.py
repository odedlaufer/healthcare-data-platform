"""mpi_deid_omop (FR-AF2, FR-AF4): from the raw zone to a checked OMOP CDM.

Runs when all three sources have landed (the raw-zone assets fhir_ingest updates), in order:

- Matching: standardise the person records, link them into golden persons with Splink, and
  score the links against the ground truth, failing below DQ-07 (FR-MPI1 to MPI6).
- De-identification: the deid zone, then the clinical notes with Presidio (FR-DE1 to DE4).
  Four note workers fit the worker's 2 GB (docs/benchmarks.md).
- The PHI leak scan of deid, failing on any finding, so a note the scrubber missed stops the
  run before the CDM is built from it (FR-DE5, DQ-08, CH-2); then dbt builds the CDM with its
  tests (FR-CDM2, DQ-10), and the scan runs again over deid, the CDM and the marts.
- The vocabulary mapping gate (DQ-11). It reports without blocking until the vocabularies
  include SNOMED and ICD10, which Hospital A's conditions need (ADR-010): set DQ11_BLOCKING.
- DQD and its gate (FR-CDM7, DQ-12), then Achilles (FR-CDM8), run in the R container through
  its job service, so Airflow needs no Docker access (ADR-012).

Every task runs the platform's own command (see hdp_worker_check); a failed gate exits
non-zero, which fails the run there.
"""

from datetime import timedelta

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import Asset, dag

RUN_PLATFORM = 'cd "$HDP_CODE" && "$HDP_PYTHON" -m'
# The raw zone of each source, updated by fhir_ingest (keep the URIs in step with it).
RAW_ASSETS = [Asset(f"hdp://raw_phi/{source}") for source in ("hospital_a", "mimic", "clinic_b")]
# Keep in step with CLINIC_B_NOISE and CLINIC_B_SEED in the Makefile (a test checks it).
CLINIC_B_NOISE = "medium"
CLINIC_B_SEED = "20261103"
NOTES_WORKERS = 4
# False until SNOMED and ICD10 are loaded (ADR-010); then the gate blocks the run.
DQ11_BLOCKING = False
DQ11_REPORT_ONLY = (
    ' || echo "DQ-11 below the gate: reported in ops.mapping_rate, not blocking until SNOMED'
    ' and ICD10 are loaded (ADR-010)"'
)


def platform(task_id: str, command: str, minutes: int) -> BashOperator:
    return BashOperator(
        task_id=task_id,
        bash_command=f"{RUN_PLATFORM} {command}",
        execution_timeout=timedelta(minutes=minutes),
    )


@dag(
    schedule=RAW_ASSETS,
    catchup=False,
    max_active_runs=1,
    # One at a time: every step reads what the one before wrote.
    max_active_tasks=1,
    tags=["mpi", "deid", "omop"],
)
def mpi_deid_omop() -> None:
    (
        platform("mpi_standardise", "mpi.standardise", 15)
        >> platform("mpi_match", "mpi.match", 30)
        >> platform(
            "mpi_score",
            f"mpi.score --noise-level {CLINIC_B_NOISE} --seed {CLINIC_B_SEED} --gate",
            10,
        )
        >> platform("deid_build", "deid.build", 30)
        >> platform("deid_notes", f"deid.notes --workers {NOTES_WORKERS}", 60)
        >> platform("phi_scan_deid", "deid.scan --gate --schemas deid", 20)
        >> platform("cdm_build", "hdp_env.dbt_runner build --full-refresh --exclude tag:dq11", 45)
        >> platform("phi_scan", "deid.scan --gate", 20)
        >> platform(
            "dq11_gate",
            "hdp_env.dbt_runner test --select tag:dq11"
            + ("" if DQ11_BLOCKING else DQ11_REPORT_ONLY),
            15,
        )
        >> platform("dqd", "ohdsi.jobs dqd", 90)
        >> platform("dq12_gate", "ohdsi.dqd_gate data/ohdsi/dqd/dqd_results.json", 5)
        >> platform("achilles", "ohdsi.jobs achilles", 90)
    )


mpi_deid_omop()
