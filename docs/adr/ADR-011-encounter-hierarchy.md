# ADR-011: Encounters that are part of another are visit details

- Status: Accepted
- Date: 2026-12-10
- Relates to: FR-CDM2 (visit_occurrence, visit_detail), ADR-010

## Context

MIMIC-IV's FHIR export has three kinds of encounter, told apart by the identifier system:
hospital admissions (`encounter-hosp`, 275 in the demo), ED stays (`encounter-ed`, 222) and
ICU stays (`encounter-icu`, 140). Every ICU stay and 172 of the ED stays point to their
hospital admission through `Encounter.partOf`; 50 ED stays had no admission.

The first CDM build made every encounter a visit. ICU and ED stays became visits of their
own that overlapped their admission, so MIMIC's inpatient visits were counted twice, and the
records charted in the ICU were not tied to the admission.

The encounter class did not help either: on a MIMIC hospital admission it carries the
admission type (`EMER`, `OBSENC`, `AMB`, `SS`), not the setting, so 119 emergency admissions
were ER visits (9203) rather than inpatient ones.

## Decision

- The flattener keeps `Encounter.partOf` and the first identifier's system (the URL naming
  the kind of identifier, never its value). Rows already loaded are filled from their stored
  resource by migration 021; deid carries `part_of_key` as a record key, like every reference.
- A top-level encounter is a visit_occurrence. An encounter that is part of another is a
  visit_detail under its top-level encounter's visit, with `parent_visit_detail_id` when
  nested deeper. Its records keep the visit and also get the detail.
- A visit spans its details, so an admission through the ED starts in the ED.
- Where the source names the kind of encounter (`omop_encounter_kinds`), it decides the
  concept: a hospital admission is 9201, or 262 (Emergency Room and Inpatient Visit) when it
  has an ED stay; an ED stay is 9203; an ICU stay detail is 32037 (Intensive Care). Otherwise
  the encounter class decides, as for Synthea.

## Consequences

- MIMIC's visits are its 275 admissions and 50 stand-alone ED stays; 312 ED and ICU stays
  are visit details. Hospital A has no `partOf`, so its visits are unchanged.
- Analyses of ICU care use visit_detail (concept 32037) and the records' visit_detail_id.
- Synthea encounters carry no hierarchy; if a future source does, it needs no new code.
