-- migrate:up
SET LOCAL ROLE engineer;

CREATE TABLE truth.injected_phi (
    document_id  text NOT NULL,
    patient_id   text NOT NULL,
    kind         text NOT NULL CHECK (kind IN ('name', 'phone', 'mrn', 'date')),
    value        text NOT NULL CHECK (value <> ''),
    start_offset integer NOT NULL CHECK (start_offset >= 0),
    end_offset   integer NOT NULL,
    loaded_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (document_id, start_offset),
    CHECK (end_offset - start_offset = char_length(value))
);
CREATE INDEX injected_phi_patient_id_idx ON truth.injected_phi (patient_id);
COMMENT ON TABLE truth.injected_phi IS
    'Ground truth for de-identification (FR-SRC4): every synthetic PHI value planted into Hospital A notes. Scoring only (FR-DE5); never read by the pipeline.';
COMMENT ON COLUMN truth.injected_phi.document_id IS 'HAPI DocumentReference id of the planted note.';
COMMENT ON COLUMN truth.injected_phi.start_offset IS
    'Character offset of the value in the planted note text; end_offset is exclusive.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
DROP TABLE truth.injected_phi;
RESET ROLE;
