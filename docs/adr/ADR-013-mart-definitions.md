# ADR-013: How the marts define readmission, length of stay, the diabetes cohort and ED trends

- Status: Accepted
- Date: 2026-12-13
- Relates to: FR-AN1 to FR-AN5, DQ-15, ADR-005, ADR-010

## Context

The PRD names four marts but leaves their definitions open, and two facts of this platform
shape them:

- The vocabularies have no SNOMED yet (the Athena licence is pending), so Hospital A's
  conditions are all concept 0. Concept sets built on SNOMED concepts would be empty.
- Synthea codes every condition in SNOMED, so Hospital A's source codes are SNOMED codes.

## Decision

- **Condition groups** (seed `condition_groups`): diabetes, heart failure, sepsis, pneumonia,
  COPD, asthma, chronic kidney disease, hypertension, in that priority. A condition is in a
  group when its standard concept descends from the group's SNOMED concept, or, while it is
  unmapped, when its source code is one of the group's SNOMED codes. Once SNOMED is loaded
  the concepts take over with no change to the models.
- **Readmission (FR-AN1)**: every inpatient stay (9201, or 262 through the ED) is an index
  stay. A readmission is the person's next inpatient stay starting after the discharge and
  within 30 days; a stay starting before the discharge is a transfer or overlap. Unplanned:
  the readmission came through the ED, or followed an ED visit in the day before. A rate
  counts only index stays the person is observed for 30 days after.
- **Length of stay (FR-AN2)**: inpatient stays, and MIMIC's ICU stays apart, by condition
  group (the first by priority among the stay's conditions, else "other") and month of
  discharge: count, mean, median and 90th percentile in days.
- **Diabetes and HbA1c (FR-AN3)**: the diabetes group; the last HbA1c (LOINC 4548-4 and
  17856-6, in %); in control below 7.0 % (var `hba1c_control_below`). A person never tested
  is neither in nor out of control.
- **ED trends (FR-AN4)**: emergency visits (9203, and 262) by day and hour of arrival, and the
  conditions recorded at them, ranked.
- **Researcher views (FR-AN5)**: aggregates only, in `marts`, the only objects there the
  researcher role can read. A count from 1 to 10 is shown as NULL, and so is a rate or
  statistic built from one. DQ-15 tests that no researcher view shows such a count, and that
  the readmission rate and mean stay are plausible.

## Consequences

- Until SNOMED is loaded, grouping covers Hospital A by source code and MIMIC only where
  its ICD codes map to standard concepts; the marts show which conditions fell in "other".
- Dates are each person's shifted dates (FR-DE2), so monthly figures are approximate by up
  to the shift window; counts and rates are not affected.
- The definitions are simplified (no CMS planned-readmission algorithm, no exclusion of
  deaths or transfers to another hospital) and are documented here for reviewers.
