# ADR-008: Clinic B is a demographics-only registry

- Status: Accepted
- Date: 2026-12-08
- Amends: PRD section 4 (data sources: Clinic B "plus their visits") and FR-SRC3

## Context

The PRD describes Clinic B as a registry export of about 3,000 patients, half of them the
same people as in Hospital A with injected noise, "plus their visits". Its role is to be "a
second provider with its own IDs": the source that patient matching (FR-MPI1 to FR-MPI6) has
to link to Hospital A.

The Clinic B generator (FR-SRC3) writes patients and their ground truth only. Matching is
complete without visits and meets its gate across three noise levels and two seeds
(docs/benchmarks.md, Phase 3). Visits would have to be generated from nothing: Clinic B has
no clinical source of its own, so they would be synthetic encounters unrelated to anything in
Hospital A.

## Decision

- Clinic B stays a demographics-only registry: the nightly CSV extract of patients
  (FR-ING6), matched into golden persons, and carried into `deid.person` (and so
  `cdm.person`) for the people who exist only there.
- No Clinic B visits are generated, landed or modelled. The OMOP CDM's clinical tables come
  from Hospital A and MIMIC.
- Revisit if a later phase needs a second provider's clinical records, for example to test
  row-level security by care site (GOV-2) with more than two providers.

## Consequences

- Clinic B patients without a Hospital A match appear in `cdm.person` with no visits or
  clinical events; DQD checks and marts must allow persons with no observation period beyond
  their registration, or exclude them explicitly (decided in Phase 4).
- GOV-2 is tested with two providers, Hospital A and MIMIC, as separate care sites.
- The generator, loader and accounting stay as they are; nothing is removed.
