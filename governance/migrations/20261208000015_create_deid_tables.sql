-- migrate:up
-- The de-identified zone (FR-DE1 to FR-DE3): the clinical records of every golden person keyed
-- by pseudonyms, with every date shifted by the person's offset and no direct identifiers.
-- Analyst and steward read through deid's default privileges; deid.person_map, which links a
-- pseudonym back to its golden person and holds the date shift, is steward-only.
SET LOCAL ROLE engineer;

CREATE TABLE deid.person_map (
    golden_id        text PRIMARY KEY,
    person_key       text NOT NULL UNIQUE CHECK (person_key ~ '^[0-9a-f]{64}$'),
    date_shift_days  integer NOT NULL
        CHECK (date_shift_days BETWEEN -365 AND 365 AND date_shift_days <> 0)
);
REVOKE ALL ON deid.person_map FROM analyst;
COMMENT ON TABLE deid.person_map IS
    'Golden person to pseudonym (HMAC-SHA256 of golden_id with a key held outside the database, FR-DE1) and date shift (FR-DE2). Re-identifies the zone: steward only.';

CREATE TABLE deid.person (
    person_key      text PRIMARY KEY CHECK (person_key ~ '^[0-9a-f]{64}$'),
    sources         text[] NOT NULL,
    gender          text NOT NULL CHECK (gender IN ('male', 'female', 'other', 'unknown')),
    birth_date      date,
    aged_90_plus    boolean NOT NULL,
    deceased        boolean NOT NULL,
    deceased_at     timestamptz,
    state           text CHECK (state ~ '^[A-Z]{2}$'),
    zip3            text CHECK (zip3 ~ '^[0-9]{3}$'),
    race_code       text,
    ethnicity_code  text,
    CHECK (NOT (aged_90_plus AND birth_date IS NOT NULL))
);
COMMENT ON TABLE deid.person IS
    'One row per golden person (FR-DE1 to FR-DE3), demographics from its anchor record. No names, address lines, cities, phones or record numbers.';
COMMENT ON COLUMN deid.person.sources IS 'Sources the person has records in (hospital_a, clinic_b, mimic).';
COMMENT ON COLUMN deid.person.birth_date IS 'Shifted by the person''s date shift; NULL when aged_90_plus.';
COMMENT ON COLUMN deid.person.aged_90_plus IS 'Over 89 at death or at the build date: birth date withheld (Safe Harbor).';
COMMENT ON COLUMN deid.person.zip3 IS 'First 3 digits of the ZIP code; 000 for the prefixes Safe Harbor restricts (under 20,000 people).';

CREATE TABLE deid.encounter (
    encounter_key     bigint PRIMARY KEY,
    person_key        text NOT NULL REFERENCES deid.person (person_key),
    source            text NOT NULL,
    status            text,
    class_code        text,
    type_system       text,
    type_code         text,
    type_display      text,
    start_at          timestamptz,
    end_at            timestamptz,
    location_key      bigint,
    organization_key  bigint,
    practitioner_key  bigint,
    reason_system     text,
    reason_code       text,
    reason_display    text
);
CREATE INDEX deid_encounter_person_idx ON deid.encounter (person_key);

CREATE TABLE deid.condition (
    condition_key        bigint PRIMARY KEY,
    person_key           text NOT NULL REFERENCES deid.person (person_key),
    encounter_key        bigint,
    source               text NOT NULL,
    clinical_status      text,
    verification_status  text,
    category_code        text,
    code_system          text,
    code                 text,
    code_display         text,
    onset_at             timestamptz,
    abatement_at         timestamptz,
    recorded_at          timestamptz
);
CREATE INDEX deid_condition_person_idx ON deid.condition (person_key);

CREATE TABLE deid.observation (
    observation_key     bigint PRIMARY KEY,
    person_key          text NOT NULL REFERENCES deid.person (person_key),
    encounter_key       bigint,
    source              text NOT NULL,
    status              text,
    category_code       text,
    code_system         text,
    code                text,
    code_display        text,
    effective_at        timestamptz,
    value_number        double precision,
    value_unit          text,
    value_unit_code     text,
    value_code_system   text,
    value_code          text,
    value_code_display  text,
    value_text          text
);
CREATE INDEX deid_observation_person_idx ON deid.observation (person_key);
COMMENT ON COLUMN deid.observation.value_text IS
    'Free-text value as recorded; covered by the PHI leak scan (FR-DE5).';

CREATE TABLE deid.medication_request (
    medication_request_key  bigint PRIMARY KEY,
    person_key              text NOT NULL REFERENCES deid.person (person_key),
    encounter_key           bigint,
    source                  text NOT NULL,
    status                  text,
    intent                  text,
    medication_system       text,
    medication_code         text,
    medication_display      text,
    medication_key          bigint,
    authored_at             timestamptz,
    requester_key           bigint
);
CREATE INDEX deid_medication_request_person_idx ON deid.medication_request (person_key);

CREATE TABLE deid.procedure (
    procedure_key    bigint PRIMARY KEY,
    person_key       text NOT NULL REFERENCES deid.person (person_key),
    encounter_key    bigint,
    source           text NOT NULL,
    status           text,
    code_system      text,
    code             text,
    code_display     text,
    performed_start  timestamptz,
    performed_end    timestamptz
);
CREATE INDEX deid_procedure_person_idx ON deid.procedure (person_key);

CREATE TABLE deid.immunization (
    immunization_key  bigint PRIMARY KEY,
    person_key        text NOT NULL REFERENCES deid.person (person_key),
    encounter_key     bigint,
    source            text NOT NULL,
    status            text,
    vaccine_system    text,
    vaccine_code      text,
    vaccine_display   text,
    occurrence_at     timestamptz
);
CREATE INDEX deid_immunization_person_idx ON deid.immunization (person_key);

COMMENT ON COLUMN deid.encounter.encounter_key IS
    'Keyed HMAC of the source record (first 63 bits): stable across rebuilds, not reversible without the key. Every *_key column is built the same way.';

CREATE TABLE ops.deid_accounting (
    run_id          text NOT NULL,
    table_name      text NOT NULL,
    raw_rows        bigint NOT NULL CHECK (raw_rows >= 0),
    deid_rows       bigint NOT NULL CHECK (deid_rows >= 0),
    no_person_rows  bigint NOT NULL CHECK (no_person_rows >= 0),
    shift_errors    bigint NOT NULL CHECK (shift_errors >= 0),
    matched         boolean GENERATED ALWAYS AS
        (raw_rows = deid_rows + no_person_rows AND shift_errors = 0) STORED,
    recorded_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, table_name)
);
COMMENT ON TABLE ops.deid_accounting IS
    'Every de-identification build per table: raw rows = de-identified rows + rows without a golden person, and no date moved by anything but its person''s shift (DQ-09).';
COMMENT ON COLUMN ops.deid_accounting.shift_errors IS
    'De-identified dates that differ from the raw date by anything but exactly the person''s shift (DQ-09: intervals preserved).';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
DROP TABLE ops.deid_accounting;
DROP TABLE deid.immunization;
DROP TABLE deid.procedure;
DROP TABLE deid.medication_request;
DROP TABLE deid.observation;
DROP TABLE deid.condition;
DROP TABLE deid.encounter;
DROP TABLE deid.person;
DROP TABLE deid.person_map;
RESET ROLE;
