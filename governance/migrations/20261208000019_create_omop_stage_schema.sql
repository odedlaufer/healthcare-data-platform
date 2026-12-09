-- migrate:up
-- Build state for the OMOP CDM (FR-CDM2): dbt's id maps and staging tables, which link the
-- de-identified keys to OMOP's integer ids. Owned by engineer; no other role may use it, so
-- nothing is granted and no default privileges are set.
CREATE SCHEMA omop_stage AUTHORIZATION engineer;
COMMENT ON SCHEMA omop_stage IS
    'dbt build state for cdm (id maps, staging, seeds). Engineer only.';

-- migrate:down
DROP SCHEMA omop_stage CASCADE;
