# Architecture decision records

| ADR | Decision | Status |
| --- | --- | --- |
| [ADR-001](ADR-001-stack.md) | Technology stack | Accepted |
| [ADR-002](ADR-002-zone-and-role-model.md) | Zone and role model | Accepted |
| [ADR-003](ADR-003-ohdsi-r-container.md) | OHDSI R tools in an isolated, pinned container | Accepted |
| [ADR-004](ADR-004-adt-transport.md) | The ADT feed travels on a RabbitMQ quorum queue | Accepted |
| ADR-005 | Only free vocabularies; unmapped codes reported, never forced | Accepted (PRD 10.3) |
| [ADR-006](ADR-006-object-storage-seaweedfs.md) | SeaweedFS instead of MinIO | Accepted |
| [ADR-007](ADR-007-laptop-scale.md) | Laptop scale: 2,000-patient default population | Accepted |
| [ADR-008](ADR-008-clinic-b-demographics-only.md) | Clinic B is a demographics-only registry (no visits) | Accepted |
| [ADR-009](ADR-009-licence-restricted-codes-and-dq11.md) | Records coded only in a paid vocabulary are reported apart from DQ-11 | Accepted |
| [ADR-010](ADR-010-dq11-gates-hospital-a.md) | DQ-11 gates Hospital A; MIMIC's mapping is measured and reported | Accepted |
| [ADR-011](ADR-011-encounter-hierarchy.md) | Encounters that are part of another are visit details | Accepted |
| [ADR-012](ADR-012-ohdsi-job-service.md) | Airflow runs the OHDSI R tools through a job service, not the Docker socket | Accepted |
| [ADR-013](ADR-013-mart-definitions.md) | How the marts define readmission, length of stay, the diabetes cohort and ED trends | Accepted |
| [ADR-014](ADR-014-audit-trail.md) | The audit trail is read from Postgres's JSON log, through Postgres | Accepted |
| [ADR-015](ADR-015-row-access-and-masking.md) | Row-level security by source, and masking views for the de-identified person | Accepted |
| [ADR-016](ADR-016-catalog-deployment.md) | OpenMetadata on the platform's Postgres, with one-off ingestion runs | Accepted |
| [ADR-017](ADR-017-vocab-refresh.md) | A new vocabulary release is tested beside the live one, then switched | Accepted |
| [ADR-018](ADR-018-scale-test-deferred.md) | The 100,000-patient scale test is deferred; its cost is projected from measured runs | Accepted |
| [ADR-019](ADR-019-launch-deferrals.md) | What the launch defers | Accepted |
