# ADR-018: The 100,000-patient scale test is deferred; its cost is projected from measured runs

- Status: Accepted
- Date: 2026-12-15
- Relates to: PRD Phase 7 (scale test at 100,000 patients), PRD section 3 (full rebuild time),
  ADR-007

## Context

Phase 7 asks for a scale test at 100,000 patients with the rebuild time recorded. ADR-007
measured what a patient costs on the build machine (Apple M4 Pro, 24 GB RAM, about 47 GB of
free disk) and set the laptop default at 2,000 living patients (2,294 with the deceased
Synthea adds). Every stage has since run at that scale (docs/benchmarks.md).

The disk, not the time, rules a larger run out on this machine:

| Measure, per patient (ADR-007, docs/benchmarks.md) | At 2,294 (measured) | At 100,000 (projected) |
| --- | --- | --- |
| Synthea JSON, 1.8 MB, held while loading | about 4 GB | about 180 GB |
| HAPI database, about 10 MB | 23 GB | about 1 TB |
| FHIR resources, about 1,011 | 2,319,427 | about 101 million |

The landing zone, the raw, de-identified and CDM schemas each hold the resources again on top
of that; they were not measured separately.

## Decision

- The scale test is not run for launch. The platform's results are reported at the laptop
  scale of ADR-007, and say so.
- Its cost is projected from the measured stage times on the same machine, scaled linearly by
  43.6 (100,000 over the 2,294 Hospital A patients measured):

  | Stage | Measured at laptop scale | Projected at 100,000 |
  | --- | --- | --- |
  | Generate Hospital A (Synthea) | 54 s | about 40 min |
  | Load into HAPI (1,865 resources/s) | 20 min 44 s | about 15 h |
  | Pseudonyms, date shifts, generalisation (2,694 persons) | 2 min 17 s | about 1 h 40 min |
  | Note scrubbing (142,920 notes, 12 workers) | 8 min 18 s | about 6 h |
  | PHI leak scan | 33 s | not projected: it reads distinct values, which grow more slowly than rows |

  The export, flattening, matching, dbt and DQD stages were not timed separately at laptop
  scale, so they are not projected. A linear projection is a lower bound for anything that
  sorts or joins; Splink's blocking keeps matching close to linear, and the CDM build's joins
  are on indexed keys.
- Nothing in the pipeline depends on the population: the run is
  `make hospital-a SYNTHEA_POPULATION=100000` and then the rest of the build as usual, on a
  machine with about 1.5 TB of free disk and the memory to run 12 scrubbing workers.

## Consequences

- The PRD's rebuild-time metric is recorded at laptop scale only (docs/benchmarks.md).
- HAPI dominates both the disk and the time. A larger run would first retire HAPI search
  parameters the export does not use (up to about 60% of its storage, ADR-007), or have Synthea
  write Bulk Data NDJSON straight into the landing zone, which skips the source system and so
  FR-SRC2's load path.
- Note scrubbing is the slowest stage after the load. It parallelises by worker, so it scales
  with cores and memory rather than with code changes.
