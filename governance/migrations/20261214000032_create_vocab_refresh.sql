-- migrate:up
-- FR-AF3: the vocab_refresh DAG loads a new Athena release beside the live one, builds and
-- checks a CDM against it, then switches (ADR-017). The schemas it works in are made here, by
-- the admin, so the engineer role needs no right to create schemas:
-- - vocab_next: the new release, loaded and validated;
-- - omop_stage_next, cdm_next, ops_next, marts_next: the test build against it;
-- - vocab_prev: the release replaced by the last switch, kept for a rollback.
-- engineer owns them; no other role enters them.
CREATE SCHEMA IF NOT EXISTS vocab_next AUTHORIZATION engineer;
CREATE SCHEMA IF NOT EXISTS vocab_prev AUTHORIZATION engineer;
CREATE SCHEMA IF NOT EXISTS omop_stage_next AUTHORIZATION engineer;
CREATE SCHEMA IF NOT EXISTS cdm_next AUTHORIZATION engineer;
CREATE SCHEMA IF NOT EXISTS ops_next AUTHORIZATION engineer;
CREATE SCHEMA IF NOT EXISTS marts_next AUTHORIZATION engineer;
COMMENT ON SCHEMA vocab_next IS 'vocab_refresh: the release being tested (FR-AF3, ADR-017).';
COMMENT ON SCHEMA vocab_prev IS 'vocab_refresh: the release the last switch replaced, for a rollback.';
COMMENT ON SCHEMA cdm_next IS 'vocab_refresh: the test build of the CDM against vocab_next.';

SET LOCAL ROLE engineer;
CREATE TABLE ops.vocab_refresh (
    run_id       text NOT NULL,
    release      text NOT NULL,
    step         text NOT NULL CHECK (step IN ('validated', 'compared', 'switched', 'rolled_back')),
    passed       boolean NOT NULL,
    details      jsonb NOT NULL,
    recorded_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, step)
);
COMMENT ON TABLE ops.vocab_refresh IS
    'vocab_refresh runs (FR-AF3, CH-4): the validation, the old and new mapping rates and DQD pass rates, and whether the release was switched in.';
GRANT SELECT ON ops.vocab_refresh TO quality_viewer;
RESET ROLE;

-- migrate:down
DROP TABLE IF EXISTS ops.vocab_refresh;
DROP SCHEMA IF EXISTS marts_next CASCADE;
DROP SCHEMA IF EXISTS ops_next CASCADE;
DROP SCHEMA IF EXISTS cdm_next CASCADE;
DROP SCHEMA IF EXISTS omop_stage_next CASCADE;
DROP SCHEMA IF EXISTS vocab_prev CASCADE;
DROP SCHEMA IF EXISTS vocab_next CASCADE;
