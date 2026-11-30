-- migrate:up
SET LOCAL ROLE engineer;

CREATE TABLE truth.patient_links (
    clinic_b_mrn          text PRIMARY KEY CHECK (clinic_b_mrn ~ '^CB[0-9]{6}$'),
    hospital_a_patient_id text UNIQUE,
    noise                 jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(noise) = 'array'),
    loaded_at             timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE truth.patient_links IS
    'Ground truth for patient matching (FR-SRC3): which Hospital A patient each Clinic B patient really is. Scoring only (FR-MPI6); never read by the pipeline.';
COMMENT ON COLUMN truth.patient_links.hospital_a_patient_id IS
    'HAPI Patient id in Hospital A; NULL when the patient exists only in Clinic B. Each Hospital A patient appears at most once.';
COMMENT ON COLUMN truth.patient_links.noise IS
    'Noise applied to this record, in order: [{kind, field, before, after}].';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
DROP TABLE truth.patient_links;
RESET ROLE;
