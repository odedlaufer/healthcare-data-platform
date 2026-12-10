# ADR-009: Records coded only in a paid vocabulary are reported apart from DQ-11

- Status: Accepted
- Date: 2026-12-09
- Amends: PRD section 7 (DQ-11) and the Phase 4 gate; follows ADR-005 (free vocabularies only)

## Context

DQ-11 requires 98% of records in every OMOP table to map to a standard concept, for both
Synthea and MIMIC. ADR-005 keeps the platform to vocabularies that are free to download from
Athena, so the paid ones (ADA CDT, CPT4) are never loaded.

Synthea codes its dental procedures in ADA CDT only: 22,097 of Hospital A's 304,269
procedure records (7%), with no second coding in the same resource. Without CDT they cannot
map, and Hospital A's procedures could not exceed about 93% whatever else is done.

The alternatives were a hand-made CDT-to-SNOMED mapping, which is clinical work without
review, or keeping the gate strict and recording it as failed for a reason that is a licence,
not data quality.

## Decision

- A code system whose vocabulary is licence-restricted is marked so in
  `dbt/seeds/fhir_code_systems.csv` (ADA CDT and CPT4).
- Its records stay in the CDM with concept 0 and their source value, as OMOP prescribes for
  unmapped codes, and every code is listed in `ops.unmapped_codes` with the reason
  "licence-restricted vocabulary (ADR-009)".
- `ops.mapping_rate` counts them in a column of their own and leaves them out of the rate
  that DQ-11 checks: mapped records over records that could be mapped with free vocabularies.
- Licensing CDT or CPT4 later only means loading the vocabulary and clearing the flag.

## Consequences

- DQ-11 measures the mapping the platform controls; the licence gap is visible next to it,
  never hidden in it.
- Analyses of dental procedures in the CDM see concept 0 and must use the source value.
- The exclusion applies only to code systems marked in the seed, by name; anything else that
  does not map still counts against the gate.
