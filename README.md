# Healthcare Data Platform: FHIR to OMOP, with governance

[![ci](https://github.com/odedlaufer/healthcare-data-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/odedlaufer/healthcare-data-platform/actions/workflows/ci.yml)
[![governance](https://github.com/odedlaufer/healthcare-data-platform/actions/workflows/governance.yml/badge.svg)](https://github.com/odedlaufer/healthcare-data-platform/actions/workflows/governance.yml)
[![pipeline](https://github.com/odedlaufer/healthcare-data-platform/actions/workflows/pipeline.yml/badge.svg)](https://github.com/odedlaufer/healthcare-data-platform/actions/workflows/pipeline.yml)
[![docs](https://github.com/odedlaufer/healthcare-data-platform/actions/workflows/docs.yml/badge.svg)](https://odedlaufer.github.io/healthcare-data-platform/)

A data platform that takes patient records from hospital systems to the OMOP Common Data
Model used in health research. It matches each patient across sources, removes what
identifies them, and proves every step with audit, lineage and data-quality checks. Built end
to end on synthetic and openly licensed data; it runs on a laptop.

**2,294 synthetic hospital patients to OMOP CDM 5.4: 95.7% DQD pass rate, 100% matching
precision, zero PHI leaks.**

![A record's path through the platform, from the hospital sources across the
de-identification boundary to the marts](docs/media/tour.gif)

[Watch the 35-second tour](docs/media/tour.mp4) or read the
[project site](https://odedlaufer.github.io/healthcare-data-platform/): how each part works,
the mapping specification, the data-quality report, the runbook and every decision.

## Why healthcare data is different

- **Standards everywhere.** Records arrive as FHIR resources and HL7 v2 messages, coded in
  SNOMED, LOINC, RxNorm and ICD; research needs one model (OMOP) with mapped vocabularies.
- **The same patient exists many times.** Each system has its own identifiers, typos and old
  addresses, and there is no national patient ID to join on.
- **Privacy is a legal requirement.** Identifiers must go before data reaches analysts, and
  every read of identified data must be auditable.
- **Quality failures are clinical risks.** An unmapped code, an impossible date or a missing
  visit silently biases a study.

## Architecture

Data moves left to right through zones. Left of the boundary, records identify people and
only the data steward reads them; right of it, everything is pseudonymous.

| Zone | Schema | Holds | Who reads it |
| --- | --- | --- | --- |
| Landing | object storage | FHIR Bulk Data exports and clinic drops, as sent | engineer |
| Raw | `raw_phi` | Typed tables, every exported line loaded or quarantined | steward |
| Patient index | `mpi` | One golden person per real person, linked across sources | steward |
| De-identified | `deid` | Keyed pseudonyms, shifted dates, generalised places, scrubbed notes | analyst |
| CDM | `cdm`, `vocab` | OMOP CDM 5.4, coded against OHDSI Athena vocabularies | analyst |
| Marts | `marts` | Readmissions, length of stay, diabetes control, emergency trends | analyst; researchers through views that suppress cells under 11 |
| Census | `census` | Live bed occupancy from HL7 v2 admit, transfer and discharge messages | census viewer (counts), steward |

Across every zone: pgaudit on identified data with alerts, row-level security by source,
masking views, lineage and PII/PHI tags in OpenMetadata, and quality gates from matching to
small-cell suppression. Airflow runs it in order every day.

Built with PostgreSQL 16, dbt, HAPI FHIR, Splink, Microsoft Presidio, OHDSI's Data Quality
Dashboard and Achilles (R), Apache Airflow 3, RabbitMQ, OpenMetadata and Metabase; Python
3.12 with uv, mypy strict, ruff and pytest; Docker Compose and GitHub Actions.

## Results

Measured at the laptop scale of [ADR-007](docs/adr/ADR-007-laptop-scale.md): 2,294 Hospital A
patients from Synthea, 600 in Clinic B (300 of them also in Hospital A) and 100 from the
MIMIC-IV demo.

| Check | Target | Result |
| --- | --- | --- |
| Resource accounting | exported = loaded + quarantined | exact for 2,319,427 FHIR resources |
| PHI leakage in de-identified data | 0 | 0 findings in 129,264 values; 0 of 9,026 planted identifiers left |
| Patient matching | precision ≥ 99%, recall ≥ 95% | precision 100% at every noise level; recall 99.3% to 100% |
| OHDSI Data Quality Dashboard | ≥ 95%, no required check failed | 95.7% (1,224 of 1,279), no required check failed |
| Census accuracy | matches the truth | 0 mismatches at 366 instants |
| Census latency | p95 < 5 s | p95 6.7 ms |
| Fault injection | each handled as designed | 5 of 5 ([results](docs/fault-injection.md)) |

Details: [matching across noise levels and seeds](docs/benchmarks.md),
[data-quality report](docs/dqd-report.md), [build times](docs/benchmarks.md).

### De-identification

| Element | Treatment |
| --- | --- |
| Names, street address, phone, email, SSN, MRN, licence numbers | Removed |
| Patient identifiers | HMAC-SHA256 pseudonym; the key is kept outside the database |
| Dates | Shifted by a per-patient offset; intervals between events preserved |
| ZIP code | First 3 digits only |
| Age over 89 | Grouped as 90 or over |
| Clinical notes | Presidio and custom recognisers; a note is dropped if the scan is unsure |
| Small counts in research outputs | Suppressed below 11 |

A leak scan runs on every build over every text column of the de-identified zone, the CDM and
the marts, with identifiers planted in the source notes to prove it finds them. Any finding
fails the run and nothing is published.

### Screenshots

![Clinical quality dashboard: readmission rate by year, HbA1c control, length of stay by
condition group, emergency arrivals by hour](docsite/images/clinical-quality.jpg)

![Bed census dashboard: occupied beds by unit now and by hour](docsite/images/bed-census.jpg)

![OpenMetadata lineage from the FHIR Encounter endpoint through the raw, de-identified and
CDM tables to the marts](docsite/images/lineage.jpg)

## Run it

You need Docker with about 8 GB of memory for the demo (12 GB for the full build with the
catalog), [uv](https://docs.astral.sh/uv/) and GNU Make. The full laptop-scale build needs
about 40 GB of free disk, most of it for the FHIR server's database.

**The demo**: a 200-patient platform from empty, the size CI tests, in about 40 minutes (more
the first time, while images build):

```sh
git clone https://github.com/odedlaufer/healthcare-data-platform
cd healthcare-data-platform
make up && make demo
```

`make up` creates the secrets in `.env` (git-ignored, mode 600) and starts the warehouse.
`make demo` generates the patients, exports them over FHIR, matches, de-identifies and builds
the CDM, replays 90 days of ADT messages into the live census, creates the dashboards, then
opens the platform portal: what each zone holds, every gate's last result and where each tool
is. It codes the CDM against the small test vocabulary CI uses, because Athena's
vocabularies need an account; load them with `make vocab` for real mapping rates.

`make demo` stops if the platform already holds patients. To run it beside an existing
build, stop that one (`make down` keeps its data), clone the repository into another folder
and run `COMPOSE_PROJECT_NAME=hdp-demo make up demo` there.

**The full build** follows the same steps at 2,000 patients, with MIMIC-IV, the Athena
vocabularies, DQD, Achilles and the catalog: `make help` lists every target in order, and the
[runbook](docs/runbook.md) covers rotating keys, re-identifying on legal request, rebuilding
and replaying.

`make check` runs lint, types and the unit tests (over 2,000, with coverage held at 80% or more), as CI does.

## Scope

Every requirement of the product brief is traced to where it is built and tested in
[docs/requirements.md](docs/requirements.md). A few are deferred, with what stands in for
them, in [ADR-019](docs/adr/ADR-019-launch-deferrals.md): incremental upserts, Slack alerts,
a per-task run table, TLS between services and retention rules. The 100,000-patient scale
test is deferred for disk (about 1 TB in the FHIR server alone) and projected from measured
runs in [ADR-018](docs/adr/ADR-018-scale-test-deferred.md).

## Data

All data is synthetic or openly licensed: Synthea patients, and the openly published,
de-identified MIMIC-IV demo on FHIR (ODbL). No real patient data is used, and no attempt is
made to re-identify anyone. Sources, licences and citations are in
[docs/data-sources.md](docs/data-sources.md). The project demonstrates privacy controls; it is
not a HIPAA compliance attestation.

## License

[MIT](LICENSE)
