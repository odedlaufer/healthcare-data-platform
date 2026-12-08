-- migrate:up
-- Clinic B's registry extract (FR-ING6): the rows that passed validation, and the ones that did
-- not with the rule they broke. Identified: steward read and pgaudit come from raw_phi's
-- default privileges.
SET LOCAL ROLE engineer;

CREATE TABLE raw_phi.clinic_b_patient (
    mrn          text PRIMARY KEY,
    first_name   text NOT NULL,
    last_name    text NOT NULL,
    dob          date NOT NULL,
    sex          text NOT NULL CHECK (sex IN ('M', 'F', 'U')),
    street       text,
    city         text,
    state        text,
    zip          text,
    phone        text,
    line_number  integer NOT NULL CHECK (line_number > 1),
    run_id       text NOT NULL,
    loaded_at    timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE raw_phi.clinic_b_patient IS
    'Clinic B registry extract, one row per valid line of the newest drop (FR-ING6). Values as the clinic wrote them (upper case, digits-only phone); only dob is parsed from MM/DD/YYYY. Identified: steward only, audited.';
COMMENT ON COLUMN raw_phi.clinic_b_patient.mrn IS 'Clinic B''s own patient identifier.';
COMMENT ON COLUMN raw_phi.clinic_b_patient.line_number IS 'Line of the extract, the header being line 1.';

CREATE TABLE raw_phi.clinic_b_quarantine (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id          text NOT NULL,
    line_number     integer NOT NULL CHECK (line_number > 1),
    mrn             text,
    rule            text NOT NULL,
    detail          text NOT NULL,
    fields          jsonb NOT NULL,
    quarantined_at  timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE raw_phi.clinic_b_quarantine IS
    'Clinic B extract lines that failed validation (FR-ING6), replaced on every load. Identified: steward only, audited.';
COMMENT ON COLUMN raw_phi.clinic_b_quarantine.rule IS
    'field_count, missing_mrn, missing_name, dob, dob_future, sex, zip, phone, duplicate_mrn.';
COMMENT ON COLUMN raw_phi.clinic_b_quarantine.fields IS 'The line''s fields as read, as a JSON array.';

COMMENT ON TABLE ops.resource_accounting IS
    'Resource accounting per type per run (FR-ING4): NDJSON lines exported, or extract rows for Clinic B (resource_type clinic_b_patient), = raw rows + quarantined rows (DQ-03).';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
COMMENT ON TABLE ops.resource_accounting IS
    'Resource accounting per type per run (FR-ING4): NDJSON lines exported = raw rows + quarantined rows (DQ-03).';
DROP TABLE raw_phi.clinic_b_quarantine;
DROP TABLE raw_phi.clinic_b_patient;
RESET ROLE;
