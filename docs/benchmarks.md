# Benchmarks

The PRD's rebuild metric (section 3) is the time from FHIR export to OMOP plus the Data Quality
Dashboard. That chain exists end to end from Phase 4, so its baseline is recorded then and must
not regress by Phase 7. Phase 1 records the source build that feeds it.

## Phase 1: source build from empty (2026-11-30)

Command: `make fhir-reset hospital-a clinic-b`, at the laptop scale of ADR-007 (2,000 living
Hospital A patients plus the 294 deceased Synthea adds; Clinic B 600 patients, 300 of them shared).

| Stage | Time | Output |
| --- | --- | --- |
| Reset HAPI, generate Hospital A (Synthea) | 54 s | 2,294 patients |
| HAPI startup | 26 s | |
| Load into HAPI | 20 min 44 s | 2,296 bundles, 2,319,427 resources, 0 failures (1,865 resources/s) |
| Plant PHI and load its truth (includes starting the core stack) | 2 min 18 s | 2,781 notes, 9,026 values |
| Clinic B and its truth | 33 s | 600 patients, 300 linked |
| **Total** | **24 min 55 s** | |

Gate check after the run: HAPI serves 2,294 patients; `truth.patient_links` has 600 rows and
`truth.injected_phi` 9,026.

### Not part of the rebuild (cached)

| Item | Time | Notes |
| --- | --- | --- |
| MIMIC-IV demo on FHIR, first download | about 25 min | 30 files, 51.9 MB; bound by PhysioNet (about 34 KB/s); skipped once landed |
| Athena vocabularies (Phase 0) | 1 min 49 s | 9 tables, about 79 million rows |

### Storage

| Item | Size |
| --- | --- |
| HAPI database (Hospital A) | 23 GB |
| Landing zone (MIMIC demo) | 51.9 MB |
| Synthea JSON | about 4 GB while loading, then deleted (regenerable) |

### Reproducibility

With the same seeds and reference date (`-r` and `-e`), two full-scale Synthea runs are
byte-identical. Re-running PHI planting writes nothing and produces an identical truth file;
Clinic B output is identical across runs.

### Environment

Apple M4 Pro, 24 GB RAM; Docker Desktop 28.4 with 11.7 GB of memory. Containers from other
projects were paused during the run.

### Method

Every output line of the run was timestamped (`date +%H:%M:%S`), and stage times are the gaps
between the first line of consecutive stages.

## Phase 3: patient matching across noise levels (2026-12-08)

Command: `make mpi-sweep`. For each Clinic B generator seed and noise level, Clinic B is
regenerated from Hospital A, landed, loaded, standardised and matched (Splink 5, automatic
link at 0.99, review from 0.80), then scored against `truth.patient_links` into
`ops.match_score` (FR-MPI6). 300 true pairs and 300 Clinic B-only patients per run; about
65 s per run, 6 min 30 s in all.

| Noise | Seed | Links | Correct | Precision | Recall | In review | DQ-07 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| low | 20261103 | 300 | 300 | 1.0000 | 1.0000 | 0 | pass |
| low | 20261104 | 300 | 300 | 1.0000 | 1.0000 | 0 | pass |
| medium | 20261103 | 300 | 300 | 1.0000 | 1.0000 | 0 | pass |
| medium | 20261104 | 300 | 300 | 1.0000 | 1.0000 | 0 | pass |
| high | 20261103 | 298 | 298 | 1.0000 | 0.9933 | 0 | pass |
| high | 20261104 | 300 | 300 | 1.0000 | 1.0000 | 0 | pass |

The two pairs missed at high noise scored below the review threshold; each carried a typo, a
transposed date of birth and a missing phone. No run linked a wrong patient.

### What this does and does not show

- The thresholds are not tuned to one noise level: the same model and thresholds pass DQ-07
  at all three levels and both seeds (PRD risk: overfitting to injected noise).
- The generator's noise is milder than real registries: it never changes a ZIP code or a
  phone digit, never adds a second Clinic B record for one person, and never creates
  look-alike people (twins, shared households, common names). Every true pair keeps at least
  two strong exact fields, so these scores are an upper bound for real data.
- Nickname noise reached only 1 or 2 pairs per run, because few Synthea given names are in
  the generator's nickname table; the alias comparison is unit-tested but barely measured.

## Phase 3: de-identification (2026-12-08)

Same machine as Phase 1, at the laptop scale of ADR-007: 2,694 golden persons (2,294
Hospital A, 300 Clinic B only, 100 MIMIC).

| Stage | Command | Time | Output |
| --- | --- | --- | --- |
| Pseudonyms, date shifts, generalisation | `make deid-build` | 2 min 17 s | 2,694 persons (52 aged 90 or more); 2,737,322 record keys; 2,733,196 rows in 6 tables, 0 shift errors |
| Note scrubbing, 2,000-note sample | `make deid-notes DEID_NOTES_LIMIT=2000` | 13.8 s | 145 notes/s including model loading; nothing written |
| Note scrubbing | `make deid-notes` | 8 min 18 s | 142,920 notes, 287 notes/s with 12 workers; none dropped |
| PHI leak scan | `make deid-scan` | 33 s | 154 columns, 129,264 distinct values, 0 findings; 0 of 9,026 planted values found |
| **Total, without the sample** | | **11 min 7 s** | |

Rows per table: observation 2,032,146; procedure 307,681; encounter 143,557; medication
request 130,409; condition 86,141; immunization 33,262. Every table balanced (raw =
de-identified + no person, with no rows lacking a person).

### Notes

- Note scrubbing dominates. Each worker loads its own spaCy model (`en_core_web_md`, an
  estimated 300 MB, not measured), so the rate depends on the workers memory allows: the
  default is the CPU count less 2 (12 here). The Airflow worker container has 2 GB, which
  fits about 4 workers; the `mpi_deid_omop` DAG (FR-AF2) decides between fewer workers and
  more memory.
- The first leak scan found 9 values in terminology columns (5 RxNorm drug names with FDA
  application numbers, 4 MIMIC observation names such as "GI #1 Tube Place Check"). Both
  were false positives of the deterministic patterns, fixed before the run above.
- The planted PHI follows a few sentence templates. The scrubber does not use them (generic
  patterns and Presidio's named-entity model), but the scan proves it only against these
  formats.
