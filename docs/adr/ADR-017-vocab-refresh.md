# ADR-017: A new vocabulary release is tested beside the live one, then switched

- Status: Accepted
- Date: 2026-12-14
- Relates to: FR-AF3, CH-4, FR-CDM1, DQ-11, DQ-12, ADR-005, ADR-012

## Context

FR-AF3 asks for a `vocab_refresh` DAG that loads a new Athena release into a new schema,
runs dbt against it in a test run, then switches; CH-4 asks that it validates before
switching and compares DQD between the old release and the new. A release changes which
codes map to which standard concepts, so a release that looks complete can still make the
CDM worse. Athena downloads need an account, so a release cannot be fetched unattended.

## Decision

- **Beside, not over**: migration 032 creates the schemas the refresh works in, owned by
  engineer, entered by no other role: `vocab_next` (the new release), `omop_stage_next`,
  `cdm_next`, `ops_next`, `marts_next` (the test build) and `vocab_prev` (the release the last
  switch replaced). The admin creates them, so the engineer role still cannot create schemas.
- **Load**: `load_vocab --schema vocab_next`, tables made like vocab's, the same row
  accounting as a normal load.
- **Validate**: every table has rows and none is below 90% of the live release; no 'Maps to'
  or ancestor row points at a concept the release lacks. It lists the vocabularies whose
  version changes.
- **Test build**: dbt builds the whole project from `vocab_next` into the `_next` schemas
  (vars `vocab_schema` and `schema_suffix`; `generate_schema_name` adds the suffix), with its
  tests. `cdm_next` first gets every CDM table, so DQD finds the ones dbt does not build.
- **DQD old against new**: the R job service has a `dqd_next` task: DQD on `cdm_next` with
  `vocab_next`, into `results.dqdashboard_results_next` and `data/ohdsi/dqd_next`.
- **Compare**: every mapping rate (source by CDM table) and DQD, old against new. The switch
  is blocked when a mapping rate falls by more than half a point or the new build misses
  DQ-12.
- **Switch**: one transaction moves each live table to `vocab_prev` and each new one into
  `vocab`, giving the new tables the live tables' grants; readers see one release or the
  other. The live CDM is then rebuilt on it. `make vocab-rollback` swaps back.
- **Record**: each deciding step writes `ops.vocab_refresh` under the run id (validation,
  the old and new rates and DQD, the switch), readable by the data-quality dashboard's role.
- **Trigger**: the DAG has no schedule; it runs by hand with the release's folder under
  `data/vocab` (mounted read-only into Airflow). `make vocab-refresh` runs the same steps
  from the host.

## Consequences

- A refresh needs room for a second vocabulary and a second CDM for a while; `cleanup`
  empties the test schemas, and `vocab_prev` keeps one release for a rollback.
- The DQD comparison needs the OHDSI image rebuilt once (`make ohdsi-image`) for the
  `dqd_next` task.
- A release that adds SNOMED and ICD10 is exactly this path: the mapping rates should rise,
  and then `DQ11_BLOCKING` can be turned on (ADR-010).
