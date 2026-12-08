-- migrate:up
-- FHIR resources of a type without typed columns (FR-ING3): MIMIC's Medication,
-- MedicationAdministration, MedicationDispense, MedicationStatement, Location, Organization and
-- Specimen. Kept whole with their patient, so resource accounting stays exact; the CDM models
-- decide which types need typed columns (Phase 4). Identified: steward only, audited.
SET LOCAL ROLE engineer;

CREATE TABLE raw_phi.fhir_other_resource (
    source         text NOT NULL,
    resource_type  text NOT NULL,
    resource_id    text NOT NULL,
    version_id     text,
    last_updated   timestamptz,
    run_id         text NOT NULL,
    patient_id     text,
    resource       jsonb NOT NULL,
    loaded_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, resource_type, resource_id),
    CHECK (resource ->> 'resourceType' = resource_type),
    CHECK (resource ->> 'id' = resource_id)
);
CREATE INDEX fhir_other_resource_patient_idx
    ON raw_phi.fhir_other_resource (source, patient_id);
COMMENT ON TABLE raw_phi.fhir_other_resource IS
    'FHIR resources of a type without typed columns, kept whole (FR-ING3). Identified: steward only, audited.';
COMMENT ON COLUMN raw_phi.fhir_other_resource.patient_id IS
    'The Patient that subject or patient references; NULL when it references another type or nothing.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
DROP TABLE raw_phi.fhir_other_resource;
RESET ROLE;
