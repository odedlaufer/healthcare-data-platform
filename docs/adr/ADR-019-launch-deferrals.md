# ADR-019: What the launch defers

- Status: Accepted
- Date: 2026-12-15
- Relates to: PRD definition of done ("all FR, GOV and DQ requirements implemented or
  explicitly deferred in the decisions log"), FR-ING5, FR-AF5, OBS-1, OBS-4, OBS-5, SEC-2,
  SEC-3, ADR-018

## Context

Every FR, GOV, DQ and CH requirement of the PRD was checked against the code for launch
(docs/requirements.md lists where each one is built and tested). A few are not built, or are
built in part. None of them weakens a privacy or quality gate: each is about running the
platform for longer, or with more people, than a laptop build needs.

## Decision

These are deferred, each with what stands in for it now:

| Requirement | Not built | What there is instead |
| --- | --- | --- |
| FR-ING5 incremental loads | The upsert on (source, resource id, version) and flags for deleted resources | Incremental exports land (`make fhir-export FHIR_EXPORT_SINCE=...`), but the flattener refuses them; every load is a full export, and full loads are idempotent |
| FR-AF5 failure callbacks | Slack callbacks and SLA alerts | A failed task fails its DAG run, visible in Airflow; every gate exits non-zero |
| OBS-1 `ops.pipeline_runs` | One table of rows in and out and duration for every task | Each stage records its own accounting in `ops` (resources, de-identification, matching, leak scan, DQD, census); Airflow keeps task durations |
| OBS-4 ADT metrics | Stored message rates and consumer lag | Latency is stored per message and scored (p95); every message is kept with its ACK or NAK and the reason (`raw_phi.adt_message`), so dead letters can be counted; RabbitMQ's management UI shows rates and queue depth live |
| OBS-5 freshness | Freshness per table in the catalog, and alerts to Slack | Lineage per table (GOV-7) and quality results per table (GOV-10) are in the catalog |
| SEC-2 TLS | TLS between services | Postgres requires SCRAM passwords (no trust); every port is bound to 127.0.0.1 and services talk on one private Docker network |
| SEC-3 retention | Deleting landed files and raw rows after 30 days | Synthea output is deleted after loading (ADR-007); landed files are gzipped and kept |
| PRD 7.1, separate service accounts per DAG | A login per DAG | Airflow tasks connect with the platform's admin login; the audit log names the DAG and task of every connection (GOV-6) |
| Scale test at 100,000 patients | The run | Projected from measured runs (ADR-018) |

Two known gaps in what is built:

- The DQD report covers the CDM as a whole, which holds Synthea and MIMIC together; the PRD
  asks for one per source. DQD has no per-source filter, so this needs a CDM per source.
- MIMIC-IV conditions do not reach `cdm.condition_occurrence` yet; MIMIC's other records do,
  and MIMIC's mapping is measured and reported apart from the gate (ADR-010).

## Consequences

- The README and the site state the scale the results were measured at and link this record.
- The order to build them in, if the platform ran for real: SEC-3 and SEC-2 first (they are
  controls), then FR-AF5 with OBS-1 (someone has to hear about failures), then FR-ING5 (daily
  loads stop being full exports).
