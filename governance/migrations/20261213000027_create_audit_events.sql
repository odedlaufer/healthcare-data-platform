-- migrate:up
-- The audit trail in the warehouse (GOV-4 to GOV-6). Postgres writes its log as JSON lines
-- (log_destination jsonlog); audit.load reads the new lines of each file and keeps:
-- - pgaudit's entries: reads and writes on raw_phi and mpi (object audit), role and DDL
--   changes everywhere (session audit);
-- - refused access (SQLSTATE 42501) and failed logins (class 28).
-- Rules then raise alerts. The statements can hold identifying values, so audit.events is
-- for the steward and the engineer only; the governance dashboard reads the counts views.
SET LOCAL ROLE engineer;

CREATE TABLE audit.log_offset (
    log_file   text PRIMARY KEY,
    bytes_read bigint NOT NULL CHECK (bytes_read >= 0),
    loaded_at  timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE audit.log_offset IS 'How far audit.load has read each Postgres log file.';

CREATE TABLE audit.events (
    event_id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    logged_at        timestamptz NOT NULL,
    user_name        text,
    database_name    text,
    application_name text,
    session_id       text,
    severity         text NOT NULL,
    sql_state        text,
    kind             text NOT NULL CHECK (kind IN ('audit', 'denied', 'login_failed')),
    audit_class      text,
    command          text,
    object_type      text,
    object_name      text,
    message          text NOT NULL,
    statement        text,
    session_line     bigint,
    log_file         text NOT NULL,
    log_offset       bigint NOT NULL,
    loaded_at        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (log_file, log_offset)
);
CREATE INDEX events_logged_at_idx ON audit.events (logged_at);
CREATE INDEX events_object_idx ON audit.events (object_name) WHERE object_name IS NOT NULL;
COMMENT ON COLUMN audit.events.log_offset IS
    'Byte position of the entry in its log file: with the file, what makes a reload skip it.';
COMMENT ON TABLE audit.events IS
    'Audit events from the Postgres log (GOV-5): pgaudit entries, refused access and failed logins. Statements may hold identifying values: steward and engineer only.';

CREATE TABLE audit.alerts (
    event_id        bigint PRIMARY KEY REFERENCES audit.events,
    rule            text NOT NULL,
    raised_at       timestamptz NOT NULL DEFAULT now(),
    acknowledged_at timestamptz
);
COMMENT ON TABLE audit.alerts IS
    'Events that break an access rule (GOV-6): identified data read or written outside the steward role, an Airflow DAG run or a platform tool; refused access; failed logins.';

-- For the governance dashboard (FR-AN6): who touched identified data, when and how much;
-- no statement text.
CREATE VIEW audit.identified_access_by_day AS
SELECT date_trunc('day', logged_at)::date AS day, user_name,
       split_part(application_name, '/', 1) AS via, audit_class, object_name,
       count(*)::integer AS statements
FROM audit.events
WHERE kind = 'audit' AND audit_class IN ('READ', 'WRITE')
GROUP BY 1, 2, 3, 4, 5;
COMMENT ON VIEW audit.identified_access_by_day IS
    'Reads and writes of raw_phi and mpi per day, user, kind of client (airflow, hdp, other) and table (GOV-5).';

CREATE VIEW audit.alerts_by_day AS
SELECT date_trunc('day', e.logged_at)::date AS day, a.rule, e.user_name,
       count(*)::integer AS alerts,
       count(*) FILTER (WHERE a.acknowledged_at IS NULL)::integer AS open
FROM audit.alerts a JOIN audit.events e USING (event_id)
GROUP BY 1, 2, 3;
COMMENT ON VIEW audit.alerts_by_day IS 'Alerts per day, rule and user, and how many are still open (GOV-6).';

GRANT USAGE ON SCHEMA audit TO steward;
GRANT SELECT ON audit.events, audit.alerts, audit.identified_access_by_day, audit.alerts_by_day
    TO steward;
GRANT UPDATE (acknowledged_at) ON audit.alerts TO steward;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
DROP VIEW audit.alerts_by_day, audit.identified_access_by_day;
DROP TABLE audit.alerts, audit.events, audit.log_offset;
REVOKE USAGE ON SCHEMA audit FROM steward;
RESET ROLE;
