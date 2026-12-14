# Runbook

Procedures for the people who run the platform. Each says who may do it, what it changes, the
commands, and how to check the result. Commands run from the repository root on the host;
`make help` lists every target. Nothing here prints a secret: values stay in `.env` (mode 600)
and reach containers as Docker secrets (SEC-1).

## Rotate the de-identification key

Who: the engineer, with the steward's agreement. When: on a schedule, or at once if the key
may have leaked.

`DEID_HMAC_KEY` keys every pseudonym, record key and date shift (FR-DE1, FR-DE2). A new key
gives every person a new pseudonym and a new shift, so every de-identified and CDM row is
rebuilt, and nothing keyed by the old key can be linked to the new data. Before rotating:

- Pseudonyms released before the rotation can no longer be re-identified once the old key and
  `deid.person_map` are rebuilt. If a legal hold covers a released extract, resolve it first
  (see re-identification below).
- Expect a full rebuild of the de-identified zone and the CDM; scrubbing the notes is the
  longest step.

```sh
make rotate-deid-key CONFIRM=yes
```

This replaces the key in `.env`, recreates the Airflow services if they run (they read the key
when they start), then runs `deid-build`, `deid-notes`, `deid-scan`, `cdm-build` and
`cdm-gate`. The old key is gone from `.env` when it finishes; delete any copy of `.env` made
before.

Check: `deid-build` reports every table balanced and DQ-09 holds (each date moved by exactly
the person's new shift); `deid-scan` passes DQ-08; `cdm-gate` passes DQ-11. Then refresh what
reads the CDM: `make catalog-sync` and, if the dashboards run, `make metabase-up`.

## Rotate any other secret

Who: the engineer.

```sh
make rotate-secret NAME=<variable in .env>
```

This writes a new value for that one variable. Then make the services that use it pick it up:

| Secret | Then run |
| --- | --- |
| `AIRFLOW_DB_PASSWORD`, `AIRFLOW_*` | `make up` (re-applies the Airflow login), then `docker compose --profile core --profile airflow up -d --force-recreate --wait` for the Airflow services, or `make airflow-up` if they are stopped |
| `METABASE_*`, `*_DASHBOARD_PASSWORD` | `make metabase-up` (the init re-applies every dashboard login and the provisioning updates the data sources), after `docker compose --profile core --profile metabase up -d --force-recreate metabase` |
| `OPENMETADATA_DB_PASSWORD`, `OPENMETADATA_FERNET_KEY`, `CATALOG_INGEST_PASSWORD` | `docker compose --profile core --profile openmetadata up -d --force-recreate openmetadata`, then `make catalog-up` |
| `OPENMETADATA_ADMIN_PASSWORD` | OpenMetadata keeps the admin's password itself: change it in its UI (Settings, then the admin's profile) to the new value in `.env` |
| `RABBITMQ_PASSWORD` | `docker compose --profile core --profile adt up -d --force-recreate`, then `make adt-up` |
| `HAPI_DB_PASSWORD` | `docker compose --profile core --profile fhir up -d --force-recreate`, then `make fhir-up` |
| `OHDSI_JOB_TOKEN` | `make airflow-up` (the job service and Airflow share it) |
| `S3_ACCESS_KEY`, `S3_SECRET_KEY` | `docker compose --profile core up -d --force-recreate seaweedfs`, then `make up` |
| `DEID_HMAC_KEY` | Not this way: `make rotate-deid-key`, above |

The token-signing key pair of OpenMetadata (`OPENMETADATA_JWT_PRIVATE_KEY` and
`OPENMETADATA_JWT_PUBLIC_KEY`) is replaced as a pair: delete both lines from `.env`, run
`make secrets`, recreate `openmetadata`, then run `make catalog-up`, which checks the
ingestion bot's token.

The admin password of Postgres (`POSTGRES_PASSWORD`) must change in Postgres before anything
restarts with the new value. Generate it, then set it from `.env` through standard input, so it
is never on a command line (pgaudit redacts it in the audit log). The running Postgres
container still holds the old password, which is what the connection uses; then restart
everything with the new one:

```sh
make rotate-secret NAME=POSTGRES_PASSWORD
sed -n 's/^POSTGRES_PASSWORD=\(.*\)/ALTER ROLE hdp_admin PASSWORD '"'"'\1'"'"';/p' .env \
  | docker compose --profile core exec -T postgres sh -c \
    'PGPASSWORD="$(cat /run/secrets/postgres_password)" exec psql -q -U hdp_admin -d healthcare'
make down && make up
```

Check, for every rotation: the services you restarted report healthy (`docker compose ps`), and
their live tests pass (`make test-airflow`, `make test-metabase`, `make test-catalog`,
`make test-adt`, `make test-fhir`).

## Re-identify a person on legal request

Who: the data steward only, on a documented request approved by someone else (the privacy
officer or legal counsel). Never for analysis, never on a verbal request.

The request names the person by their CDM `person_source_value`: the first 32 hex digits of
their pseudonym, which the analyst or researcher asking can see. The tool runs as the steward
role, the only one that reads `deid.person_map` (the link from pseudonym to golden person), and
discloses the source records: each source's name, its id for the patient and its record
number, which the source organisation resolves to the patient. It never returns a name,
address or birth date.

```sh
uv run python -m deid.reidentify --person <32 hex digits> --case <request reference> \
  --requested-by "<who asked>" --approved-by "<who approved>"
```

It refuses a request without a case, a requester and a different approver. Each run is
recorded in `audit.reidentification` (case, requester, approver, pseudonym, number of records
disclosed, who ran it, when), which nobody can change or delete, and its reads of identified
data are in the audit log (pgaudit), where they raise an alert like any read outside the
pipeline. Acknowledge that alert on the Governance dashboard with the case reference.

Exit codes: 0 found, 1 no person with that pseudonym (check the value; after a key rotation old
pseudonyms no longer resolve), 2 a refused request.

## Rebuild the CDM

Who: the engineer. When: after a change to the dbt models or seeds, a vocabulary refresh, or a
failed run.

The whole chain from the raw zone, with every gate, is the `mpi_deid_omop` DAG:

```sh
docker compose --profile core --profile airflow exec -T airflow-scheduler airflow dags trigger mpi_deid_omop
```

From the de-identified zone only (the models changed, the data did not):

```sh
make cdm-build cdm-gate
make cdm-dqd
```

`cdm-build` rebuilds every model with its tests (DQ-10, about 5 minutes); `cdm-gate` checks
mapping (DQ-11); `cdm-dqd` runs the Data Quality Dashboard (DQ-12, needs `make ohdsi-image`
once). Then `make dqd-report` to refresh the report on the docs site, and `make catalog-sync`
if the catalog runs.

## Replay the ADT feed

Who: the engineer. When: to rebuild the census from scratch, or to test the intake.

```sh
make adt-up
make adt-reset
make adt-replay
make adt-score
```

`adt-reset` empties the live census and the queues; `adt-replay` sends the year's feed over
MLLP on an accelerated clock (`ADT_SPEED`, simulated seconds per real second, default 8640:
a day in 10 seconds); `adt-score` compares the census with the truth at every instant and
records DQ-13, DQ-14 and the latency. A replay with swapped and repeated messages, as in
fault injection CH-3: `uv run python -m adt.replay --disorder <seed>`.

## Roll back a vocabulary release

Who: the engineer. When: a release switched in by `vocab_refresh` turns out wrong.

```sh
make vocab-rollback
```

This puts back the release in `vocab_prev` (the one the last switch replaced), with its grants,
and rebuilds the CDM on it. See ADR-017.

## When a gate fails

| Gate | Meaning | First look |
| --- | --- | --- |
| DQ-07 (`mpi-score`) | Matching precision or recall below target | The steward's review queue and `ops.match_score` by noise level |
| DQ-08 (`deid-scan`) | Something identifying is in the de-identified zone | `ops.phi_scan_finding`: which table, column and detector; nothing downstream ran |
| DQ-09 (`deid-build`) | A date did not move by exactly the person's shift | `ops.deid_accounting.shift_errors`; the build was rolled back |
| DQ-10 (`cdm-build`) | A dbt test failed | The test's compiled SQL under `dbt/target/compiled` |
| DQ-11 (`cdm-gate`) | Mapping below 98% for a source and table | `ops.mapping_rate`, then `ops.unmapped_codes` for the codes |
| DQ-12 (`cdm-dqd`) | DQD pass rate below 95%, or a required check failed | `make dqd-report`, failed checks worst first |
| DQ-13, DQ-14 (`adt-score`) | The census differs from the truth, or a bed is shared | `ops.census_check` mismatches; `census.review` for held messages |
