-- migrate:up
-- The live bed census (FR-ADT3 to FR-ADT5, DQ-13, DQ-14). Built by the census consumer from
-- the ADT feed. person_key (the pseudonymous key deid uses) is in the census tables, which only
-- the steward reads; census_viewer sees counts through the two views at the end.
SET LOCAL ROLE engineer;

CREATE TABLE census.visit_state (
    visit_id      text PRIMARY KEY,
    person_key    text,
    status        text NOT NULL CHECK (status IN ('admitted', 'discharged')),
    patient_class text NOT NULL,
    unit          text NOT NULL,
    bed           text NOT NULL,
    since         timestamptz NOT NULL,
    updated_at    timestamptz NOT NULL DEFAULT clock_timestamp()
);
COMMENT ON TABLE census.visit_state IS
    'Where each visit is, after the last event applied to it (FR-ADT3).';

CREATE TABLE census.bed_state (
    unit       text NOT NULL,
    bed        text NOT NULL,
    occupied   boolean NOT NULL,
    visit_id   text,
    person_key text,
    since      timestamptz NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (unit, bed),
    CHECK (occupied = (visit_id IS NOT NULL))
);
-- DQ-13: a visit is in one bed at most.
CREATE UNIQUE INDEX bed_state_visit_idx ON census.bed_state (visit_id) WHERE occupied;
COMMENT ON TABLE census.bed_state IS
    'One row per bed ever used: occupied or free, since when (simulated time), by which visit (PRD census.bed_state).';

CREATE TABLE census.bed_history (
    visit_id text NOT NULL,
    unit     text NOT NULL,
    bed      text NOT NULL,
    from_at  timestamptz NOT NULL,
    to_at    timestamptz,
    PRIMARY KEY (visit_id, from_at),
    CHECK (to_at IS NULL OR to_at >= from_at)
);
CREATE INDEX bed_history_period_idx ON census.bed_history (unit, from_at, to_at);
COMMENT ON TABLE census.bed_history IS
    'Every stay of a visit in a bed, in simulated time: the census at any moment, for the hourly counts and scoring against truth.adt_census (DQ-14).';

CREATE TABLE census.applied_message (
    control_id  text PRIMARY KEY,
    visit_id    text NOT NULL,
    event_type  text NOT NULL,
    event_at    timestamptz NOT NULL,
    received_at timestamptz NOT NULL,
    outcome     text NOT NULL CHECK (outcome IN ('applied', 'held', 'review')),
    applied_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    latency_ms  double precision GENERATED ALWAYS AS
        (extract(epoch FROM applied_at - received_at) * 1000) STORED
);
CREATE INDEX applied_message_applied_at_idx ON census.applied_message (applied_at);
COMMENT ON TABLE census.applied_message IS
    'Every message the consumer has taken, once: a control id seen again is ignored (FR-ADT3). latency_ms is from the listener receiving it to the census taking it (OBS-4).';

CREATE TABLE census.held_event (
    control_id   text PRIMARY KEY,
    visit_id     text NOT NULL,
    event_type   text NOT NULL,
    event_at     timestamptz NOT NULL,
    received_at  timestamptz NOT NULL,
    held_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
    reason       text NOT NULL,
    message      text NOT NULL
);
CREATE INDEX held_event_visit_idx ON census.held_event (visit_id, event_at);
COMMENT ON TABLE census.held_event IS
    'Events that came before the event they depend on (an A03 before its A01), held up to 60 s for it to arrive (FR-ADT4). Steward only: the message identifies the patient.';

CREATE TABLE census.review (
    control_id  text PRIMARY KEY,
    visit_id    text NOT NULL,
    event_type  text NOT NULL,
    event_at    timestamptz NOT NULL,
    reason      text NOT NULL,
    message     text NOT NULL,
    queued_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
    resolved_at timestamptz
);
COMMENT ON TABLE census.review IS
    'Events the census could not apply: held 60 s without what they depend on, or contradicting the census (a bed already taken: DQ-13). For the steward to resolve (FR-ADT4).';

-- Counts only, for census_viewer (FR-ADT5): no visit, bed or person.
CREATE VIEW census.census_by_unit AS
SELECT unit, count(*) FILTER (WHERE occupied)::integer AS occupied, max(updated_at) AS updated_at
FROM census.bed_state
GROUP BY unit;
COMMENT ON VIEW census.census_by_unit IS 'Occupied beds per unit now (FR-ADT5).';

CREATE VIEW census.census_by_hour AS
WITH bounds AS (
    SELECT date_trunc('hour', min(from_at)) AS first_hour,
           date_trunc('hour', max(coalesce(to_at, from_at))) AS last_hour
    FROM census.bed_history
),
hours AS (
    SELECT generate_series(first_hour, last_hour, interval '1 hour') AS hour FROM bounds
)
SELECT h.hour, b.unit,
       count(*) FILTER (WHERE b.from_at < h.hour + interval '1 hour'
                          AND coalesce(b.to_at, 'infinity') > h.hour)::integer AS occupied,
       count(*) FILTER (WHERE b.from_at >= h.hour AND b.from_at < h.hour + interval '1 hour')::integer
           AS arrivals,
       count(*) FILTER (WHERE b.to_at >= h.hour AND b.to_at < h.hour + interval '1 hour')::integer
           AS departures
FROM hours h
JOIN census.bed_history b
  ON b.from_at < h.hour + interval '1 hour' AND coalesce(b.to_at, 'infinity') >= h.hour
GROUP BY h.hour, b.unit;
COMMENT ON VIEW census.census_by_hour IS
    'Per simulated hour and unit: beds occupied at any time in the hour, arrivals and departures (FR-ADT5).';

GRANT SELECT ON census.census_by_unit, census.census_by_hour TO census_viewer;
-- The steward reads every census table (default privileges) and resolves the review queue.
GRANT UPDATE (resolved_at) ON census.review TO steward;

CREATE TABLE ops.census_check (
    run_id          text PRIMARY KEY,
    instants        integer NOT NULL CHECK (instants >= 0),
    mismatches      jsonb NOT NULL CHECK (jsonb_typeof(mismatches) = 'array'),
    shared_beds     integer NOT NULL CHECK (shared_beds >= 0),
    messages        integer NOT NULL CHECK (messages >= 0),
    held            integer NOT NULL CHECK (held >= 0),
    in_review       integer NOT NULL CHECK (in_review >= 0),
    latency_p50_ms  double precision,
    latency_p95_ms  double precision,
    dq13_passed     boolean GENERATED ALWAYS AS (shared_beds = 0) STORED,
    dq14_passed     boolean GENERATED ALWAYS AS (instants > 0 AND jsonb_array_length(mismatches) = 0) STORED,
    latency_passed  boolean GENERATED ALWAYS AS (coalesce(latency_p95_ms < 5000, false)) STORED,
    recorded_at     timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE ops.census_check IS
    'Every scoring of the live census: against truth.adt_census at the end of each simulated day (DQ-14), beds held by two visits at once (DQ-13), and census latency p95 < 5 s (PRD gate).';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
DROP TABLE ops.census_check;
DROP VIEW census.census_by_hour, census.census_by_unit;
DROP TABLE census.review, census.held_event, census.applied_message, census.bed_history,
    census.bed_state, census.visit_state;
RESET ROLE;
