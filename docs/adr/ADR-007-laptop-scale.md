# ADR-007: Laptop scale for the Hospital A population

- Status: Accepted
- Date: 2026-11-29
- Amends: PRD FR-SRC1 (10,000 patients) and FR-SRC3 (Clinic B sizes) for the laptop build

## Context

The platform runs on a laptop with about 47 GB of free disk. Measured with the HAPI loader on a
200-patient Synthea sample (10 years of history):

| Measure | Value |
| --- | --- |
| Synthea JSON | 1.8 MB per patient (20 GB for 11,385 patients) |
| HAPI database | about 10 MB per patient, 5.7 times the JSON |
| Projected HAPI database at 10,000 living patients | about 107 GB |
| Load rate | about 2,200 resources per second |

Of HAPI's storage, 57% is search indexes, 16% reference links and 23% resource bodies.
`index_storage_optimized` saved only 3.5%. The pipeline also keeps its own copies later
(landing zone, warehouse, OMOP), so HAPI should stay well under half of the free disk.

## Decision

- Default Hospital A population: **2,000 living patients** (plus the deceased Synthea adds),
  with 10 years of history kept, so clinical depth is unchanged. Measured: 23 GB in HAPI for
  the 2,294 patients Synthea generates (deceased included).
- The population is a setting: `make hospital-a SYNTHEA_POPULATION=10000` runs the PRD scale
  on a machine with enough disk. Nothing in the pipeline depends on the population size.
- Clinic B keeps the PRD's ratios instead of its absolute sizes: it samples 15% of Hospital A
  patients and adds the same number of unique patients.
- Regenerable data is not kept: Synthea output is byte-identical for the same seed and takes
  minutes to generate, so `make hospital-a` deletes it after a successful load. Landing-zone
  files are stored gzipped.

## Consequences

- Reported results (matching precision and recall, DQD, mapping rates) state the population
  they were measured on.
- Retiring unused HAPI search parameters (up to about 60% of HAPI storage) remains an option
  if a larger default is needed later.
- HAPI resource history is off (`resource_dbhistory_enabled: false`), so reloads overwrite
  instead of adding versions.
