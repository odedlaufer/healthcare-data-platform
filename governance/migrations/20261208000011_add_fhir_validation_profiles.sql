-- migrate:up
-- What a validation run held resources to (FR-ING2): their declared profiles (Hospital A, US
-- Core 6.1.0) or base FHIR R4 (MIMIC, whose draft IG is not loaded into HAPI).
SET LOCAL ROLE engineer;

ALTER TABLE ops.fhir_validation
    ADD COLUMN profiles text NOT NULL DEFAULT 'declared'
        CHECK (profiles IN ('declared', 'base_r4'));
COMMENT ON COLUMN ops.fhir_validation.profiles IS
    'declared: validated against the profiles in meta.profile; base_r4: meta.profile set aside, validated against base FHIR R4.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
ALTER TABLE ops.fhir_validation DROP COLUMN profiles;
RESET ROLE;
