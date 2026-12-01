-- migrate:up
-- Flattened FHIR resources (FR-ING3): one table per resource type, typed key columns plus the
-- full resource as jsonb. Identified zone: steward read, every read and write audited (GOV-4),
-- through the default privileges of the role migration.
SET LOCAL ROLE engineer;

CREATE TABLE raw_phi.fhir_patient (
    source          text NOT NULL,
    resource_id     text NOT NULL,
    version_id      text,
    last_updated    timestamptz,
    run_id          text NOT NULL,
    mrn             text,
    family_name     text,
    given_names     text,
    birth_date      date,
    gender          text,
    deceased        boolean NOT NULL,
    deceased_at     timestamptz,
    address_line    text,
    city            text,
    state           text,
    postal_code     text,
    country         text,
    phone           text,
    race_code       text,
    ethnicity_code  text,
    resource        jsonb NOT NULL CHECK (resource ->> 'resourceType' = 'Patient'),
    loaded_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, resource_id),
    CHECK (resource ->> 'id' = resource_id)
);
COMMENT ON TABLE raw_phi.fhir_patient IS
    'FHIR Patient, one row per resource per source (FR-ING3). Identified: steward only, audited.';
COMMENT ON COLUMN raw_phi.fhir_patient.mrn IS 'Identifier whose type is MR (v2-0203).';
COMMENT ON COLUMN raw_phi.fhir_patient.given_names IS 'Given names of the official name, space-separated.';
COMMENT ON COLUMN raw_phi.fhir_patient.race_code IS 'US Core race ombCategory code.';
COMMENT ON COLUMN raw_phi.fhir_patient.ethnicity_code IS 'US Core ethnicity ombCategory code.';

CREATE TABLE raw_phi.fhir_encounter (
    source           text NOT NULL,
    resource_id      text NOT NULL,
    version_id       text,
    last_updated     timestamptz,
    run_id           text NOT NULL,
    patient_id       text,
    status           text,
    class_code       text,
    type_system      text,
    type_code        text,
    type_display     text,
    start_at         timestamptz,
    end_at           timestamptz,
    location_id      text,
    organization_id  text,
    practitioner_id  text,
    reason_system    text,
    reason_code      text,
    reason_display   text,
    resource         jsonb NOT NULL CHECK (resource ->> 'resourceType' = 'Encounter'),
    loaded_at        timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, resource_id),
    CHECK (resource ->> 'id' = resource_id)
);
CREATE INDEX fhir_encounter_patient_idx ON raw_phi.fhir_encounter (source, patient_id);
COMMENT ON TABLE raw_phi.fhir_encounter IS
    'FHIR Encounter, one row per resource per source (FR-ING3). Identified: steward only, audited.';

CREATE TABLE raw_phi.fhir_condition (
    source               text NOT NULL,
    resource_id          text NOT NULL,
    version_id           text,
    last_updated         timestamptz,
    run_id               text NOT NULL,
    patient_id           text,
    encounter_id         text,
    clinical_status      text,
    verification_status  text,
    category_code        text,
    code_system          text,
    code                 text,
    code_display         text,
    onset_at             timestamptz,
    abatement_at         timestamptz,
    recorded_at          timestamptz,
    resource             jsonb NOT NULL CHECK (resource ->> 'resourceType' = 'Condition'),
    loaded_at            timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, resource_id),
    CHECK (resource ->> 'id' = resource_id)
);
CREATE INDEX fhir_condition_patient_idx ON raw_phi.fhir_condition (source, patient_id);
COMMENT ON TABLE raw_phi.fhir_condition IS
    'FHIR Condition, one row per resource per source (FR-ING3). Identified: steward only, audited.';

CREATE TABLE raw_phi.fhir_observation (
    source              text NOT NULL,
    resource_id         text NOT NULL,
    version_id          text,
    last_updated        timestamptz,
    run_id              text NOT NULL,
    patient_id          text,
    encounter_id        text,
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
    value_text          text,
    resource            jsonb NOT NULL CHECK (resource ->> 'resourceType' = 'Observation'),
    loaded_at           timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, resource_id),
    CHECK (resource ->> 'id' = resource_id)
);
CREATE INDEX fhir_observation_patient_idx ON raw_phi.fhir_observation (source, patient_id);
COMMENT ON TABLE raw_phi.fhir_observation IS
    'FHIR Observation, one row per resource per source (FR-ING3). Components (for example blood pressure) stay in resource and are unnested by the CDM models. Identified: steward only, audited.';

CREATE TABLE raw_phi.fhir_medication_request (
    source              text NOT NULL,
    resource_id         text NOT NULL,
    version_id          text,
    last_updated        timestamptz,
    run_id              text NOT NULL,
    patient_id          text,
    encounter_id        text,
    status              text,
    intent              text,
    medication_system   text,
    medication_code     text,
    medication_display  text,
    medication_id       text,
    authored_at         timestamptz,
    requester_id        text,
    resource            jsonb NOT NULL CHECK (resource ->> 'resourceType' = 'MedicationRequest'),
    loaded_at           timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, resource_id),
    CHECK (resource ->> 'id' = resource_id)
);
CREATE INDEX fhir_medication_request_patient_idx
    ON raw_phi.fhir_medication_request (source, patient_id);
COMMENT ON TABLE raw_phi.fhir_medication_request IS
    'FHIR MedicationRequest, one row per resource per source (FR-ING3). Identified: steward only, audited.';
COMMENT ON COLUMN raw_phi.fhir_medication_request.medication_id IS
    'Medication resource id when the medication is a reference instead of a code.';

CREATE TABLE raw_phi.fhir_procedure (
    source            text NOT NULL,
    resource_id       text NOT NULL,
    version_id        text,
    last_updated      timestamptz,
    run_id            text NOT NULL,
    patient_id        text,
    encounter_id      text,
    status            text,
    code_system       text,
    code              text,
    code_display      text,
    performed_start   timestamptz,
    performed_end     timestamptz,
    resource          jsonb NOT NULL CHECK (resource ->> 'resourceType' = 'Procedure'),
    loaded_at         timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, resource_id),
    CHECK (resource ->> 'id' = resource_id)
);
CREATE INDEX fhir_procedure_patient_idx ON raw_phi.fhir_procedure (source, patient_id);
COMMENT ON TABLE raw_phi.fhir_procedure IS
    'FHIR Procedure, one row per resource per source (FR-ING3). Identified: steward only, audited.';

CREATE TABLE raw_phi.fhir_immunization (
    source           text NOT NULL,
    resource_id      text NOT NULL,
    version_id       text,
    last_updated     timestamptz,
    run_id           text NOT NULL,
    patient_id       text,
    encounter_id     text,
    status           text,
    vaccine_system   text,
    vaccine_code     text,
    vaccine_display  text,
    occurrence_at    timestamptz,
    resource         jsonb NOT NULL CHECK (resource ->> 'resourceType' = 'Immunization'),
    loaded_at        timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, resource_id),
    CHECK (resource ->> 'id' = resource_id)
);
CREATE INDEX fhir_immunization_patient_idx ON raw_phi.fhir_immunization (source, patient_id);
COMMENT ON TABLE raw_phi.fhir_immunization IS
    'FHIR Immunization, one row per resource per source (FR-ING3). Identified: steward only, audited.';

CREATE TABLE raw_phi.fhir_document_reference (
    source          text NOT NULL,
    resource_id     text NOT NULL,
    version_id      text,
    last_updated    timestamptz,
    run_id          text NOT NULL,
    patient_id      text,
    encounter_id    text,
    status          text,
    type_system     text,
    type_code       text,
    type_display    text,
    document_at     timestamptz,
    content_type    text,
    note_text       text,
    resource        jsonb NOT NULL CHECK (resource ->> 'resourceType' = 'DocumentReference'),
    loaded_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, resource_id),
    CHECK (resource ->> 'id' = resource_id)
);
CREATE INDEX fhir_document_reference_patient_idx
    ON raw_phi.fhir_document_reference (source, patient_id);
COMMENT ON TABLE raw_phi.fhir_document_reference IS
    'FHIR DocumentReference, one row per resource per source (FR-ING3). Identified: steward only, audited.';
COMMENT ON COLUMN raw_phi.fhir_document_reference.note_text IS
    'First attachment decoded as UTF-8 when it is text/*: the free text de-identification scrubs (FR-DE4).';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
DROP TABLE raw_phi.fhir_document_reference;
DROP TABLE raw_phi.fhir_immunization;
DROP TABLE raw_phi.fhir_procedure;
DROP TABLE raw_phi.fhir_medication_request;
DROP TABLE raw_phi.fhir_observation;
DROP TABLE raw_phi.fhir_condition;
DROP TABLE raw_phi.fhir_encounter;
DROP TABLE raw_phi.fhir_patient;
RESET ROLE;
