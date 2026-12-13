"""fhir_ingest (FR-AF1): land, validate and flatten every FHIR source into raw_phi with exact
resource accounting, and load Clinic B's newest drop.

Per source, in order:

- Hospital A: Bulk Data export from HAPI into the landing zone (FR-ING1), validation of a 5%
  sample against its declared US Core profiles (FR-ING2, DQ-02), then flattening with
  quarantine and resource accounting (FR-ING3, FR-ING4, DQ-01, DQ-03 to DQ-05).
- MIMIC-IV demo: download of the pinned release, every file checked against its SHA-256 and
  files already landed skipped (FR-SRC5), validation of a 5% sample against base FHIR R4, then
  flattening with accounting.
- Clinic B: load of the newest landed drop with schema validation (FR-ING6). Landing the
  extract is the clinic's side (`make clinic-b-land`).

Every task runs the platform's own command with its interpreter and mounted code (see
hdp_worker_check). A failed check exits non-zero, which fails the task and stops its source.
"""

from datetime import timedelta

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import Asset, dag

RUN_PLATFORM = 'cd "$HDP_CODE" && "$HDP_PYTHON" -m'
# Keep in step with MIMIC_RELEASE and MIMIC_SUMS_SHA256 in the Makefile (a test checks it).
MIMIC_RELEASE = "2.1.0"
MIMIC_SUMS_SHA256 = "582688e274af7523f4db1cdebcd88395628a0256084bc0cc20b14884a418b69c"


def raw_zone(source: str) -> Asset:
    """A source's raw zone, updated when its load succeeds; mpi_deid_omop runs once all three
    are (FR-AF4)."""
    return Asset(f"hdp://raw_phi/{source}")


def platform(
    task_id: str, command: str, minutes: int, retries: int = 0, outlets: list[Asset] | None = None
) -> BashOperator:
    return BashOperator(
        task_id=task_id,
        bash_command=f"{RUN_PLATFORM} {command}",
        execution_timeout=timedelta(minutes=minutes),
        retries=retries,
        retry_delay=timedelta(minutes=2),
        outlets=outlets or [],
    )


@dag(
    schedule="@daily",
    catchup=False,
    max_active_runs=1,
    # Two at a time: the tasks run in the scheduler's container (LocalExecutor, 2 GB).
    max_active_tasks=2,
    tags=["ingest"],
)
def fhir_ingest() -> None:
    (
        platform("hospital_a_export", "ingest.bulk_export --source hospital_a", 30)
        >> platform("hospital_a_validate", "ingest.validate --source hospital_a", 60)
        >> platform(
            "hospital_a_flatten",
            "ingest.raw_load --source hospital_a",
            30,
            outlets=[raw_zone("hospital_a")],
        )
    )
    (
        platform(
            "mimic_download",
            f"sources.mimic --release {MIMIC_RELEASE} --sums-sha256 {MIMIC_SUMS_SHA256}",
            30,
            retries=2,
        )
        >> platform("mimic_validate", f"ingest.validate --source mimic --run {MIMIC_RELEASE}", 30)
        >> platform(
            "mimic_flatten",
            f"ingest.raw_load --source mimic --run {MIMIC_RELEASE}",
            30,
            outlets=[raw_zone("mimic")],
        )
    )
    platform("clinic_b_load", "ingest.clinic_b load", 10, outlets=[raw_zone("clinic_b")])


fhir_ingest()
