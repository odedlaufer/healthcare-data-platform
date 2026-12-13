-- migrate:up
-- The replayed ADT feed (FR-ADT1) and its ground-truth census (PRD 5, truth.adt_census).
-- The feed's messages identify patients, as a real hospital's do: raw zone, steward read,
-- audited. The truth census is for scoring the live census only (DQ-14).
SET LOCAL ROLE engineer;

CREATE TABLE raw_phi.adt_feed (
    seq          bigint PRIMARY KEY,
    event_at     timestamptz NOT NULL,
    control_id   text NOT NULL UNIQUE,
    event_type   text NOT NULL CHECK (event_type IN ('A01', 'A02', 'A03', 'A04', 'A08')),
    visit_id     text NOT NULL,
    unit         text NOT NULL,
    bed          text NOT NULL,
    message      text NOT NULL CHECK (message LIKE 'MSH|%'),
    generated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX adt_feed_event_at_idx ON raw_phi.adt_feed (event_at, seq);
COMMENT ON TABLE raw_phi.adt_feed IS
    'HL7v2 ADT messages generated from Hospital A encounters (FR-ADT1), in replay order. Identified: steward only, audited.';
COMMENT ON COLUMN raw_phi.adt_feed.event_at IS
    'Simulated time of the event (EVN-2); the replay sends the message then, on its accelerated clock.';

CREATE TABLE truth.adt_census (
    minute   timestamptz NOT NULL,
    unit     text NOT NULL,
    occupied integer NOT NULL CHECK (occupied >= 0),
    PRIMARY KEY (minute, unit)
);
COMMENT ON TABLE truth.adt_census IS
    'Ground truth: occupied beds per unit at every simulated minute of the ADT replay, after that minute''s events. Scoring only (DQ-14); never read by the pipeline.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
DROP TABLE truth.adt_census;
DROP TABLE raw_phi.adt_feed;
RESET ROLE;
