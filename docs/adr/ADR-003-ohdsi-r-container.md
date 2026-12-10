# ADR-003: OHDSI R tools in an isolated, pinned container

- Status: Accepted
- Date: 2026-12-10
- Implements: PRD section 5 ("OHDSI tools are R packages") and FR-CDM7, FR-CDM8

## Context

The Data Quality Dashboard (DQD, about 4,000 checks) and Achilles are R packages that reach
the database through DatabaseConnector, which needs Java and a JDBC driver. The rest of the
platform is Python. Installing R, Java and their libraries on the host or in the Airflow
image would tie unrelated toolchains together, and R packages installed from CRAN without a
date drift between builds.

## Decision

- DQD and Achilles run in their own image, `ohdsi/r/Dockerfile`, as the Compose service
  `ohdsi` (profile `ohdsi`), started per run and removed after it (`make cdm-dqd`,
  `make cdm-achilles`; Airflow triggers the same container in FR-AF2).
- Pinned by construction: R by the rocker image tag (`rocker/r-ver:4.6.1`, Ubuntu 24.04),
  every R package by one dated CRAN snapshot (Posit Package Manager, 2026-12-01), and the
  PostgreSQL JDBC driver fetched once at build time. The installed versions are printed at
  build time, written to `/opt/ohdsi/versions.txt` and printed at the start of every run.
- The container connects as the platform's admin with the `engineer` role set for the
  session, so its results are owned by engineer and readable through the results schema's
  default privileges. The password comes from the Docker secret.
- DQD writes `results.dqdashboard_results` and a JSON file; the Python gate
  (`ohdsi/dqd_gate.py`) reads the file, checks DQ-12 and records the summary in `ops.dqd_run`.
  Achilles writes its tables to `results`.

## Consequences

- Upgrading DQD or Achilles is moving the snapshot date (and the R tag if needed) and
  rebuilding; the versions file shows what changed.
- The first build compiles or downloads the R dependency tree and takes 10 to 30 minutes;
  later builds reuse Docker's cache.
- One DQD run covers the whole CDM, Hospital A and MIMIC together. Separate reports per
  source need separate CDM schemas, left for when the report is published (Phase 7).
