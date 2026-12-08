-- migrate:up
-- Standardised person records for patient matching (FR-MPI1): one row per source record from
-- Hospital A and Clinic B, in one comparable shape. Identified: steward read, audited, through
-- mpi's default privileges.
SET LOCAL ROLE engineer;

CREATE TABLE mpi.person_record (
    source          text NOT NULL CHECK (source IN ('hospital_a', 'clinic_b')),
    source_id       text NOT NULL,
    given_name      text,
    given_aliases   text[] NOT NULL,
    family_name     text,
    birth_date      date,
    birth_year      integer,
    sex             text NOT NULL CHECK (sex IN ('M', 'F', 'U')),
    street          text,
    city            text,
    state           text,
    postcode        text CHECK (postcode ~ '^[0-9]{5}$'),
    phone           text CHECK (phone ~ '^[0-9]{10}$'),
    standardised_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, source_id)
);
CREATE INDEX person_record_blocking_idx ON mpi.person_record (birth_year, family_name);
COMMENT ON TABLE mpi.person_record IS
    'Hospital A and Clinic B person records, standardised for matching (FR-MPI1). Identified: steward only, audited.';
COMMENT ON COLUMN mpi.person_record.source_id IS
    'Hospital A: Patient resource id. Clinic B: the clinic''s MRN.';
COMMENT ON COLUMN mpi.person_record.given_name IS
    'First given name: accents and punctuation removed, lower case.';
COMMENT ON COLUMN mpi.person_record.given_aliases IS
    'The given name and its formal forms from an independent nickname list (carltonnorthern/nicknames), so jim and james share james.';
COMMENT ON COLUMN mpi.person_record.street IS
    'First address line, lower case, punctuation removed, common words abbreviated (street -> st).';
COMMENT ON COLUMN mpi.person_record.state IS 'USPS two-letter code.';
COMMENT ON COLUMN mpi.person_record.phone IS 'Last 10 digits.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
DROP TABLE mpi.person_record;
RESET ROLE;
