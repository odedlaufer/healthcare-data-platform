-- migrate:up
-- FHIR Encounter.partOf and the encounter's identifier system (ADR-011): MIMIC's ED and ICU
-- stays are parts of a hospital admission, and its identifier systems say which kind each
-- encounter is. The raw rows already loaded are filled from their stored resource, so nothing
-- is exported again; new loads get both from the flattener. The identifier system is a URL
-- naming a kind of record, never the identifier's value.
SET LOCAL ROLE engineer;

ALTER TABLE raw_phi.fhir_encounter
    ADD COLUMN identifier_system text,
    ADD COLUMN part_of_id text;

UPDATE raw_phi.fhir_encounter
SET identifier_system = nullif(resource #>> '{identifier,0,system}', ''),
    part_of_id = coalesce(
        substring(resource #>> '{partOf,reference}' from 'Encounter/([^/?]+)'),
        substring(resource #>> '{partOf,reference}' from '^urn:uuid:(.+)$')
    );

ALTER TABLE deid.encounter
    ADD COLUMN identifier_system text,
    ADD COLUMN part_of_key bigint;
COMMENT ON COLUMN deid.encounter.part_of_key IS
    'Record key of the encounter this one is part of (FHIR Encounter.partOf), as encounter_key.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
ALTER TABLE deid.encounter DROP COLUMN part_of_key, DROP COLUMN identifier_system;
ALTER TABLE raw_phi.fhir_encounter DROP COLUMN part_of_id, DROP COLUMN identifier_system;
RESET ROLE;
