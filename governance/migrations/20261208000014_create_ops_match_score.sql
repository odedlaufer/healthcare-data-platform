-- migrate:up
-- Patient matching scored against the ground truth (FR-MPI6, DQ-07). Counts only, no
-- identifiers, so it lives in ops with the other run metrics; run_id refers to mpi.match_run
-- without a foreign key, as the two zones are readable by different roles.
SET LOCAL ROLE engineer;

CREATE TABLE ops.match_score (
    run_id                text PRIMARY KEY,
    noise_level           text CHECK (noise_level IN ('low', 'medium', 'high')),
    seed                  bigint,
    true_pairs            integer NOT NULL CHECK (true_pairs >= 0),
    predicted             integer NOT NULL CHECK (predicted >= 0),
    correct               integer NOT NULL
        CHECK (correct >= 0 AND correct <= predicted AND correct <= true_pairs),
    true_pairs_in_review  integer NOT NULL CHECK (true_pairs_in_review >= 0),
    review_queue          integer NOT NULL CHECK (review_queue >= true_pairs_in_review),
    precision             double precision GENERATED ALWAYS AS
        (correct::double precision / nullif(predicted, 0)) STORED,
    recall                double precision GENERATED ALWAYS AS
        (correct::double precision / nullif(true_pairs, 0)) STORED,
    dq07_passed           boolean GENERATED ALWAYS AS (coalesce(
        correct::double precision / nullif(predicted, 0) >= 0.99
        AND correct::double precision / nullif(true_pairs, 0) >= 0.95, false)) STORED,
    by_noise              jsonb NOT NULL CHECK (jsonb_typeof(by_noise) = 'object'),
    scored_at             timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE ops.match_score IS
    'Every match run scored against truth.patient_links (FR-MPI6). DQ-07: precision >= 0.99 and recall >= 0.95; reported across Clinic B noise levels and seeds by make mpi-sweep.';
COMMENT ON COLUMN ops.match_score.noise_level IS
    'Noise level Clinic B was generated with, as given when scoring; NULL when not given.';
COMMENT ON COLUMN ops.match_score.true_pairs_in_review IS
    'True pairs the model found but left in the steward review queue: not linked, so not in recall yet.';
COMMENT ON COLUMN ops.match_score.by_noise IS
    'Per noise kind applied to a true pair (none for clean pairs): {kind: {pairs, linked}}. A pair with several kinds counts under each.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
DROP TABLE ops.match_score;
RESET ROLE;
