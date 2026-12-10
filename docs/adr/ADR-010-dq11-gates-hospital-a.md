# ADR-010: DQ-11 gates Hospital A; MIMIC's mapping is measured and reported

- Status: Accepted
- Date: 2026-12-10
- Amends: PRD section 7 (DQ-11) and the Phase 4 gate ("for both Synthea and MIMIC")

## Context

DQ-11 requires 98% of records in every OMOP table to map to a standard concept. Synthea
(Hospital A) codes in standard vocabularies (SNOMED, LOINC, RxNorm, CVX), and every gap there
is a vocabulary to load (ADR-005) or a paid one (ADR-009).

MIMIC codes most of its data in its own local code systems. They are mapped through OHDSI's
published MIMIC-IV mapping files (`dbt/seeds/ohdsi_mimic`), which bring MIMIC's measurements
to 97.7%. The rest does not map:

- 1,176 distinct ICU chart items (458,303 records, about 97% of MIMIC's observations), the
  long tail of ICU charting that OHDSI's files do not cover;
- drug names: 24% of MIMIC's coded prescriptions map through OHDSI's file, and 15,225
  prescriptions reference a separate Medication resource instead of carrying a code.

Reaching 98% would mean hand-mapping about 1,500 ICU items and drug names: clinical mapping
work that needs clinical review. OHDSI's own MIMIC-IV conversion keeps these as local
concepts.

## Decision

- DQ-11 blocks publishing on Hospital A only: the dbt variable `dq11_gated_sources`
  (`[hospital_a]`), used by `ops.mapping_rate.gated` and the `dq11_mapping_rate` test.
- MIMIC is measured the same way and reported in `ops.mapping_rate` and
  `ops.unmapped_codes`, with every unmapped code and the reason, but does not block.
- Adding MIMIC to the gate later (after a mapping effort) is adding it to the variable.

## Consequences

- The Phase 4 gate is met when Hospital A's tables all reach 98% (with SNOMED and ICD10
  loaded) and DQD passes.
- MIMIC's CDM has many records at concept 0 with their source value; analyses of ICU
  charting and MIMIC drugs must use source values or local mappings.
- Resolving MIMIC's Medication references in deid is worthwhile engineering for completeness
  but does not change this decision.
