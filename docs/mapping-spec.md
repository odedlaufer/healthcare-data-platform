# Mapping specification: FHIR R4 to OMOP CDM 5.4

How each record travels from its source to the CDM, and the rules on the way. The SQL in
`dbt/models` is the authority; each model's header comment states its rule, and lineage of
every step is in the catalog (GOV-7, ADR-016).

## The path

| Step | Code | From | To |
| --- | --- | --- | --- |
| Export | `ingest.bulk_export` (Hospital A), `sources.mimic` (MIMIC-IV demo), `ingest.clinic_b` (Clinic B CSV) | source systems | landing zone (SeaweedFS) |
| Flatten | `ingest.flatten`, `ingest.raw_load` | NDJSON per resource type | `raw_phi.fhir_*`, `raw_phi.clinic_b_patient`; exported = raw + quarantined (FR-ING4) |
| Link | `mpi.standardise`, `mpi.match` (Splink) | raw patients of every source | `mpi.golden_person`, `mpi.person_links` |
| De-identify | `deid.build`, `deid.notes` (Presidio) | raw tables and the links | `deid.*`: pseudonymous keys, shifted dates, generalised places; raw = deid + no person (FR-DE) |
| Model | dbt (`dbt/models/stage`, `dbt/models/omop`) | `deid.*` and `vocab.*` | `cdm.*` |
| Measure | dbt (`dbt/models/marts`) | `cdm.*` | `marts.*` and the researcher views |

## Resources to tables

| FHIR resource | Raw table | De-identified table | CDM table(s) |
| --- | --- | --- | --- |
| Patient (and Clinic B's patients) | `fhir_patient`, `clinic_b_patient` | `person` (one per golden person) | `person`, `location`, `death`, `observation_period` |
| Encounter | `fhir_encounter` | `encounter` | `visit_occurrence`; an encounter that is part of another (ED, ICU) a `visit_detail` (ADR-011); `care_site`, `provider` |
| Condition | `fhir_condition` | `condition` | by the domain of its standard concept, usually `condition_occurrence` |
| Observation | `fhir_observation` | `observation` | by domain: `measurement` (laboratory, vital signs, Measurement concepts) or `observation` |
| Procedure | `fhir_procedure` | `procedure` | by domain, usually `procedure_occurrence` |
| MedicationRequest | `fhir_medication_request` | `medication_request` | by domain, usually `drug_exposure`; `drug_era` from it |
| Immunization | `fhir_immunization` | `immunization` | `drug_exposure` (CVX) |
| DocumentReference | `fhir_document_reference` | `document_reference` (note text scrubbed) | none: notes stay in the de-identified zone |

## People

- **Identity**: one CDM person per golden person. `person_source_value` is the first 32 hex
  digits of the person's pseudonym (an HMAC of the golden id); no source identifier reaches the
  CDM.
- **Birth**: year, month and day from the shifted birth date. People over 89 have no birth date
  in deid (Safe Harbor): their year of birth is 90 years before death or the run, month and day
  are left out.
- **Gender, race, ethnicity**: the seed `omop_demographic_concepts` maps FHIR gender and the US
  Core race and ethnicity codes to OMOP concepts; anything else is concept 0, with the source
  code kept in the `_source_value` column.
- **Place**: state and 3-digit ZIP only (`cdm.location`); street, city and full ZIP never
  reach deid.
- **Observation period**: from the first to the last day of the person's visits and clinical
  events (FR-CDM6). Clinic B's people, known by demographics only, have none (ADR-008).

## Visits

- The visit concept comes from the kind of encounter where the source names one (seed
  `omop_encounter_kinds`: MIMIC's identifier systems; a hospital admission with an ED stay is
  262), else from the encounter class (seed `omop_visit_concepts`: AMB 9202, EMER 9203,
  IMP/ACUTE/SS 9201, HH 581476, VR 722455, OBSENC 581385).
- A visit spans its details: an admission through the ED starts in the ED. An encounter with no
  end ends when it starts.

## Codes

1. The code system URL names the vocabulary (seed `fhir_code_systems`); ICD codes get their dot
   back where the source drops it.
2. The source concept is the vocabulary's concept with that code; its standard concepts are its
   'Maps to' targets (a standard concept maps to itself). MIMIC's local codes go through OHDSI's
   MIMIC mapping (`mimic_local_concepts`).
3. A code with several standard targets gives several CDM rows, as OMOP prescribes. A record
   goes to the table of its standard concept's domain.
4. An unmapped record keeps concept 0 and goes to the table its source implies (a laboratory
   or vital-sign observation to `measurement`). Mapping rates per source and table are in
   `ops.mapping_rate`; DQ-11 gates them (ADR-009, ADR-010).
5. Codes from licence-restricted vocabularies (CPT4, ADA CDT) are never loaded: their records
   keep concept 0 and their source value, are listed in `ops.unmapped_codes`, and are counted
   apart from the rate DQ-11 checks (ADR-009).

## Values, units, dates

- **Measurements** keep their number and unit. Units map to UCUM concepts by their code, or by
  the unit as written when the source gives no code (MIMIC); no unit gives a NULL unit concept,
  an unmapped unit 0.
- **Drugs**: with no duration in the source, an exposure ends the day it starts.
- **Dates**: every date of a person moves by the same number of days, derived from the
  person's key (FR-DE2), so intervals survive; all times are UTC.
- **Eras**: condition and drug eras join records of one concept (drugs: their ingredients)
  across gaps of up to 30 days, OHDSI's standard eras.

## Type concepts

Records from the EHR carry type concept 32817 (EHR). `cdm.cdm_source` names the vocabulary
release the CDM was built with.
