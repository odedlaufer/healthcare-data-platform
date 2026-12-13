# ADR-012: Airflow runs the OHDSI R tools through a job service, not the Docker socket

- Status: Accepted
- Date: 2026-12-11
- Relates to: FR-AF2, FR-CDM7, FR-CDM8, ADR-003

## Context

DQD and Achilles run in their own pinned R image (ADR-003). The `mpi_deid_omop` DAG must start
them, but Airflow's tasks run inside the scheduler container, which has no Docker access.

The usual ways to give it some are mounting `/var/run/docker.sock` or using the
DockerOperator. Both let Airflow start any container with any host mount, which is
root-equivalent on the host. That is the wrong trade for a platform whose point is governed
access to patient data.

## Decision

- The same R image also runs as a small job service, `ohdsi-jobs` (plumber, `ohdsi/r/jobs.R`),
  on the Compose network only, with no published port.
- `POST /run/dqd` and `POST /run/achilles` run `run.R` to completion and answer 200 or 500.
  Only those two tasks exist; there is no way to pass a command, a path or SQL.
- The caller must send the token from the Docker secret `ohdsi_job_token` (created by
  `make secrets` like every other secret, never an environment value). The R server reads it
  from `/run/secrets`; the Airflow side reads it through hdp_env.
- The server handles one request at a time, so two jobs never overlap.
- The Airflow task (`python -m ohdsi.jobs`) waits for the service, sends the request and exits
  non-zero unless the task succeeded. DQD's results reach the DQ-12 gate through the shared
  `data/ohdsi` folder, mounted read-only into Airflow.
- `make cdm-dqd` and `make cdm-achilles` keep running the image directly from the host.

## Consequences

- Airflow gains exactly two actions on the R side, and no control of Docker.
- While a job runs, the service answers nothing else, including its health check.
- The image adds plumber, from the same dated CRAN snapshot as the other packages.
