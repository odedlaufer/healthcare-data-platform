-- migrate:up
-- Patient matching (FR-MPI2 to FR-MPI5): golden persons, the link of every source record to
-- one, the steward review queue, steward decisions and the run history with each trained
-- model. Identified: steward read and write (the review queue), audited, through mpi's
-- default privileges.
SET LOCAL ROLE engineer;

CREATE TABLE mpi.match_run (
    run_id            text PRIMARY KEY,
    auto_threshold    double precision NOT NULL,
    review_threshold  double precision NOT NULL CHECK (review_threshold <= auto_threshold),
    counts            jsonb NOT NULL,
    model             jsonb NOT NULL,
    created_at        timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE mpi.match_run IS
    'Every matching run: thresholds, counts and the trained Splink model with m and u per comparison level (FR-MPI5).';

CREATE TABLE mpi.golden_person (
    golden_id  text PRIMARY KEY,
    run_id     text NOT NULL REFERENCES mpi.match_run (run_id) DEFERRABLE INITIALLY DEFERRED
);
COMMENT ON TABLE mpi.golden_person IS
    'One row per real person across Hospital A, Clinic B and MIMIC; golden_id is its anchor record (source/source_id). Pseudonymised by de-identification (FR-DE1).';

CREATE TABLE mpi.person_links (
    source             text NOT NULL,
    source_id          text NOT NULL,
    golden_id          text NOT NULL REFERENCES mpi.golden_person (golden_id),
    match_probability  double precision CHECK (match_probability BETWEEN 0 AND 1),
    match_weight       double precision,
    decided_by         text NOT NULL CHECK (decided_by IN ('anchor', 'auto', 'steward')),
    run_id             text NOT NULL,
    PRIMARY KEY (source, source_id),
    CHECK ((decided_by = 'auto') <= (match_probability IS NOT NULL))
);
CREATE INDEX person_links_golden_idx ON mpi.person_links (golden_id);
COMMENT ON TABLE mpi.person_links IS
    'Every source record''s golden person (FR-MPI5). anchor: the record defines it; auto: linked at or above the automatic threshold; steward: linked by a steward decision.';

CREATE TABLE mpi.match_review (
    run_id             text NOT NULL,
    hospital_a_id      text NOT NULL,
    clinic_b_id        text NOT NULL,
    match_probability  double precision NOT NULL,
    match_weight       double precision NOT NULL,
    reason             text NOT NULL
        CHECK (reason IN ('uncertain', 'dq06_sex_and_year', 'already_linked')),
    PRIMARY KEY (run_id, hospital_a_id, clinic_b_id)
);
COMMENT ON TABLE mpi.match_review IS
    'Pairs for a steward to decide (FR-MPI4, DQ-06), replaced on every run. Decide by inserting into mpi.steward_decision.';

CREATE TABLE mpi.steward_decision (
    hospital_a_id  text NOT NULL,
    clinic_b_id    text NOT NULL,
    decision       text NOT NULL CHECK (decision IN ('link', 'reject')),
    decided_by     text NOT NULL DEFAULT session_user,
    decided_at     timestamptz NOT NULL DEFAULT now(),
    note           text,
    PRIMARY KEY (hospital_a_id, clinic_b_id)
);
COMMENT ON TABLE mpi.steward_decision IS
    'A steward''s decision on a pair, applied by every matching run: link always links, reject never links nor queues again (FR-MPI4).';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
DROP TABLE mpi.steward_decision;
DROP TABLE mpi.match_review;
DROP TABLE mpi.person_links;
DROP TABLE mpi.golden_person;
DROP TABLE mpi.match_run;
RESET ROLE;
