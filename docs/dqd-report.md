# OHDSI Data Quality Dashboard: sample report

The last DQD run on the platform's CDM (2026-12-13), counted as the DQ-12 gate counts:
checks that did not apply are left out, and the gate needs 95.0%
with no failed required check. Synthetic data only; counts and rates, no records.

- Checks: 2,384, of which 1,105 did not apply
- Evaluated: 1,279; passed 1,224, failed 55, could not run 0
- Pass rate: **95.7%**; DQ-12 passed

## By category

| Category | Passed | Failed | Pass rate |
| --- | --- | --- | --- |
| Completeness | 270 | 17 | 94.1% |
| Conformance | 704 | 1 | 99.9% |
| Plausibility | 250 | 37 | 87.1% |

## By CDM table

| Table | Passed | Failed or could not run | Pass rate |
| --- | --- | --- | --- |
| care_site | 20 | 0 | 100.0% |
| cdm_source | 40 | 0 | 100.0% |
| cohort | 5 | 0 | 100.0% |
| cohort_definition | 8 | 0 | 100.0% |
| condition_era | 8 | 1 | 88.9% |
| condition_occurrence | 79 | 7 | 91.9% |
| cost | 23 | 0 | 100.0% |
| death | 30 | 4 | 88.2% |
| device_exposure | 21 | 0 | 100.0% |
| dose_era | 9 | 0 | 100.0% |
| drug_era | 45 | 2 | 95.7% |
| drug_exposure | 99 | 7 | 93.4% |
| drug_strength | 43 | 1 | 97.7% |
| episode | 15 | 0 | 100.0% |
| episode_event | 4 | 0 | 100.0% |
| fact_relationship | 6 | 0 | 100.0% |
| location | 28 | 0 | 100.0% |
| measurement | 163 | 7 | 95.9% |
| metadata | 10 | 0 | 100.0% |
| note | 18 | 0 | 100.0% |
| note_nlp | 14 | 0 | 100.0% |
| observation | 82 | 5 | 94.3% |
| observation_period | 36 | 4 | 90.0% |
| payer_plan_period | 19 | 0 | 100.0% |
| person | 79 | 2 | 97.5% |
| procedure_occurrence | 85 | 7 | 92.4% |
| provider | 32 | 0 | 100.0% |
| source_to_concept_map | 10 | 0 | 100.0% |
| specimen | 17 | 0 | 100.0% |
| visit_detail | 91 | 4 | 95.8% |
| visit_occurrence | 85 | 4 | 95.5% |

## Failed checks (55; the 40 worst)

| Check | Table | Field | Rows violating | Threshold |
| --- | --- | --- | --- | --- |
| measurePersonCompleteness | condition_era |  | 100.0% | 95% |
| standardConceptRecordCompleteness | condition_occurrence | condition_concept_id | 100.0% | 5% |
| sourceConceptRecordCompleteness | condition_occurrence | condition_source_concept_id | 100.0% | 10% |
| sourceValueCompleteness | condition_occurrence | condition_source_value | 100.0% | 10% |
| plausibleValueHigh | visit_detail | visit_detail_end_date | 100.0% | 1% |
| plausibleValueHigh | visit_detail | visit_detail_end_datetime | 100.0% | 1% |
| plausibleValueHigh | visit_detail | visit_detail_start_date | 100.0% | 1% |
| plausibleValueHigh | visit_detail | visit_detail_start_datetime | 100.0% | 1% |
| standardConceptRecordCompleteness | procedure_occurrence | procedure_concept_id | 99.8% | 5% |
| sourceConceptRecordCompleteness | procedure_occurrence | procedure_source_concept_id | 99.8% | 10% |
| standardConceptRecordCompleteness | observation | unit_concept_id | 84.8% | 5% |
| plausibleValueHigh | observation | observation_date | 80.2% | 1% |
| plausibleValueHigh | observation | observation_datetime | 80.2% | 1% |
| sourceConceptRecordCompleteness | observation | observation_source_concept_id | 80.0% | 10% |
| standardConceptRecordCompleteness | observation | observation_concept_id | 78.0% | 5% |
| sourceValueCompleteness | procedure_occurrence | procedure_source_value | 76.1% | 10% |
| plausibleUnitConceptIds | measurement | measurement_concept_id | 55.4% | 5% |
| sourceValueCompleteness | drug_exposure | drug_source_value | 42.8% | 10% |
| plausibleValueHigh | observation_period | observation_period_end_date | 26.7% | 1% |
| standardConceptRecordCompleteness | measurement | unit_concept_id | 24.7% | 5% |
| plausibleValueHigh | measurement | measurement_date | 24.2% | 1% |
| plausibleValueHigh | measurement | measurement_datetime | 24.2% | 1% |
| sourceConceptRecordCompleteness | measurement | measurement_source_concept_id | 22.4% | 10% |
| sourceValueCompleteness | measurement | measurement_source_value | 18.4% | 10% |
| plausibleValueHigh | drug_exposure | drug_exposure_end_date | 12.2% | 1% |
| plausibleValueHigh | drug_exposure | drug_exposure_end_datetime | 12.2% | 1% |
| plausibleValueHigh | drug_exposure | drug_exposure_start_date | 12.2% | 1% |
| plausibleValueHigh | drug_exposure | drug_exposure_start_datetime | 12.2% | 1% |
| plausibleUnitConceptIds | measurement | measurement_concept_id | 11.5% | 5% |
| measurePersonCompleteness | observation_period |  | 11.1% | 0% |
| sourceConceptRecordCompleteness | drug_exposure | drug_source_concept_id | 10.7% | 10% |
| standardConceptRecordCompleteness | drug_exposure | drug_concept_id | 10.4% | 5% |
| plausibleValueHigh | death | death_date | 9.8% | 1% |
| plausibleValueHigh | death | death_datetime | 9.8% | 1% |
| plausibleValueLow | observation_period | observation_period_start_date | 5.4% | 1% |
| plausibleValueHigh | observation_period | observation_period_start_date | 4.2% | 1% |
| plausibleValueHigh | person | birth_datetime | 3.8% | 1% |
| plausibleValueHigh | person | year_of_birth | 3.7% | 1% |
| plausibleValueHigh | procedure_occurrence | procedure_date | 2.8% | 1% |
| plausibleValueHigh | procedure_occurrence | procedure_datetime | 2.8% | 1% |
