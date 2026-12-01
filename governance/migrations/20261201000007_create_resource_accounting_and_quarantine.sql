-- migrate:up
-- Resource accounting and quarantine (FR-ING4, DQ-01, DQ-03 to DQ-05).
SET LOCAL ROLE engineer;

-- Quarantined resources hold the same identified data as the raw tables, so they live in
-- raw_phi: steward read and pgaudit come from the zone's default privileges.
CREATE TABLE raw_phi.fhir_quarantine (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source          text NOT NULL,
    run_id          text NOT NULL,
    resource_type   text NOT NULL,
    resource_id     text,
    rule            text NOT NULL,
    detail          text NOT NULL,
    landing_key     text,
    line_number     integer CHECK (line_number > 0),
    content         text NOT NULL,
    quarantined_at  timestamptz NOT NULL DEFAULT now(),
    CHECK ((landing_key IS NULL) = (line_number IS NULL))
);
CREATE INDEX fhir_quarantine_run_idx ON raw_phi.fhir_quarantine (source, run_id, resource_type);
COMMENT ON TABLE raw_phi.fhir_quarantine IS
    'FHIR resources kept out of raw_phi.fhir_* (FR-ING4), with the rule that sent them here. Replaced with the raw tables on every full load. Identified: steward only, audited.';
COMMENT ON COLUMN raw_phi.fhir_quarantine.rule IS
    'json, resource_type, missing_id, duplicate_id, reference_type, datetime, date, number, attachment (flattening); missing_patient, orphan_patient, orphan_encounter (DQ-04); encounter_end_before_start, event_before_birth, death_before_birth (DQ-05).';
COMMENT ON COLUMN raw_phi.fhir_quarantine.landing_key IS
    'Landed file and line of a resource rejected while flattening; NULL for rules checked after loading.';
COMMENT ON COLUMN raw_phi.fhir_quarantine.content IS
    'The NDJSON line as exported, or the loaded resource for rules checked after loading.';

CREATE TABLE ops.resource_accounting (
    source            text NOT NULL,
    run_id            text NOT NULL,
    resource_type     text NOT NULL,
    exported_lines    bigint NOT NULL CHECK (exported_lines >= 0),
    raw_rows          bigint NOT NULL CHECK (raw_rows >= 0),
    quarantined_rows  bigint NOT NULL CHECK (quarantined_rows >= 0),
    matched           boolean GENERATED ALWAYS AS (exported_lines = raw_rows + quarantined_rows) STORED,
    recorded_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, run_id, resource_type)
);
COMMENT ON TABLE ops.resource_accounting IS
    'Resource accounting per type per run (FR-ING4): NDJSON lines exported = raw rows + quarantined rows (DQ-03).';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
DROP TABLE ops.resource_accounting;
DROP TABLE raw_phi.fhir_quarantine;
RESET ROLE;
