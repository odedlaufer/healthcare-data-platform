-- migrate:up
-- Every Data Quality Dashboard run's summary against DQ-12 (FR-CDM7, OBS-2): counts only, so
-- the pass rate can be followed run after run. DQD's full results are in
-- results.dqdashboard_results.
SET LOCAL ROLE engineer;

CREATE TABLE ops.dqd_run (
    run_id           text PRIMARY KEY,
    source_file      text NOT NULL,
    checks           integer NOT NULL CHECK (checks >= 0),
    not_applicable   integer NOT NULL CHECK (not_applicable >= 0),
    errors           integer NOT NULL CHECK (errors >= 0),
    passed           integer NOT NULL CHECK (passed >= 0),
    failed           integer NOT NULL CHECK (failed >= 0),
    required_failed  integer NOT NULL CHECK (required_failed >= 0),
    pass_rate        double precision GENERATED ALWAYS AS
        (passed::double precision / nullif(passed + failed + errors, 0)) STORED,
    dq12_passed      boolean GENERATED ALWAYS AS (coalesce(
        passed::double precision / nullif(passed + failed + errors, 0) >= 0.95
        AND required_failed = 0, false)) STORED,
    by_category      jsonb NOT NULL CHECK (jsonb_typeof(by_category) = 'object'),
    recorded_at      timestamptz NOT NULL DEFAULT now(),
    CHECK (checks = not_applicable + errors + passed + failed)
);
COMMENT ON TABLE ops.dqd_run IS
    'Every DQD run against DQ-12: pass rate >= 0.95 over evaluated checks (errors count as failed) and no failed isRequired check.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
DROP TABLE ops.dqd_run;
RESET ROLE;
