# ADR-016: OpenMetadata on the platform's Postgres, with one-off ingestion runs

- Status: Accepted
- Date: 2026-12-14
- Relates to: GOV-7, GOV-8, GOV-9, GOV-10, ADR-001, ADR-014

## Context

GOV-7 to GOV-10 ask for a catalog: the warehouse's structure, lineage from FHIR to the marts,
PII and PHI tags, a glossary and data-quality results, in OpenMetadata (ADR-001). OpenMetadata
needs a database of its own, a search index, and something to run its ingestion. Its quick
start brings a second Postgres, Elasticsearch and an Airflow of its own, on a laptop that
already runs Postgres, Airflow, HAPI FHIR and Metabase (PRD risk: RAM).

## Decision

- **Store**: a database `openmetadata_db` in the platform's Postgres, owned by the login
  `openmetadata`, which reaches nothing else (governance/postgres/init_openmetadata_db.sh).
  Its statements are not session-audited (`pgaudit.log = none` for that login): they are the
  catalog's bookkeeping and would bury the audit trail (ADR-014). The server's pool is kept
  at 10 connections, since the Postgres is shared.
- **Search**: Elasticsearch, single node, 512 MB heap, not exposed. It can be rebuilt from the
  catalog's database at any time.
- **Ingestion**: no OpenMetadata Airflow. Each workflow runs once in a container from
  OpenMetadata's ingestion image (`make catalog-sync`), then exits. The server's pipeline
  client is switched off.
- **What ingestion may read**: the login `catalog_ingest`, a member of `catalog_reader`, may
  connect to the warehouse and nothing more. Schemas, tables, views, columns, comments and
  view definitions come from the system catalogs, which need no privilege on the objects; no
  row of any table is read, so no data, identified or not, reaches the catalog.
- **Secrets**: the admin's first-start password is replaced on the first run
  (`catalog.provision`) with `OPENMETADATA_ADMIN_PASSWORD`. Tokens are signed by a key pair
  created for this platform (`make secrets`), not the pair OpenMetadata ships with, which is
  public. Workflows write as the ingestion bot; the admin logs in only to read its token,
  which stays in the ingestion process.
- **Lineage** (GOV-7): dbt's lineage, from the de-identified zone through the CDM to the
  marts, comes from the last build's manifest (`catalog.ingest dbt`). The steps before dbt are
  Python, so `catalog.lineage` declares them: each FHIR resource type is an API endpoint
  (`hdp_fhir.fhir_r4.<Type>`), each DAG a pipeline read from Airflow's API with its tasks, and
  each step an edge naming its DAG and task. The edges are a list in code, next to the steps
  they describe, and a unit test checks that every resource type reaches the de-identified
  zone. OpenMetadata's own Airflow connector was not used: it reads Airflow's metadata
  database, whose schema follows the Airflow version, and the API is the stable contract.
- **Tags** (GOV-8): every column gets PII.Sensitive or PII.NonSensitive, and identifiers
  PHI.Direct or PHI.Quasi (a PHI classification of the platform's own). Since no row is read,
  OpenMetadata's sampling classifier cannot run; `catalog.classify` applies rules on column
  names in the context of their zone: an identifier is Direct where the zone holds it as
  received (raw_phi, mpi, truth, census) and Quasi elsewhere. The tags are automated
  suggestions; the steward confirms or corrects them in OpenMetadata, and a reviewed tag is
  never changed by a later sync.
- **Glossary** (GOV-9): one glossary, `hdp_clinical`, in three branches: the OMOP tables
  (owned by data engineering), the concept sets (data stewards) and the measures behind the
  marts (clinical analytics, referencing ADR-013). Owners are teams, since the platform's
  people are roles, not named users. The condition groups are read from the dbt seed, so
  the glossary follows the models. Each term is attached to the tables it describes. The
  glossary has no reviewers: OpenMetadata would hold every term as a draft until approved,
  and a draft term cannot be attached to a table.
- **Quality results** (GOV-10): dbt's tests and their results come with the dbt workflow,
  from the build's run results (`make cdm-gate` now writes to target/dq11, so it no longer
  replaces them). DQD's checks run in R (ADR-003), outside OpenMetadata, so `catalog.quality`
  records each CDM table's share as one test case, `ohdsi_dqd`, counted as the DQ-12 gate
  counts; a table with a failed check shows Failed even when the gate, on the overall pass
  rate, passes.
- **Room**: `make catalog-up` stops HAPI FHIR and Metabase. Postgres and Airflow stay up.

## Consequences

- Profiling and sample data, which would read rows, are not part of the ingestion. Tag rules
  read names, not values, so a column whose name hides what it holds is caught only by the
  steward's review; the PHI leak scan (DQ-08) still checks the values of the de-identified
  zone on every run.
- An OpenMetadata upgrade migrates `openmetadata_db` (the `openmetadata-migrate` service runs
  before every start); back the database up first.
- `make down` stops the catalog too; its database lives in the platform's Postgres volume.
