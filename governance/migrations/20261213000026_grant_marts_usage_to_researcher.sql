-- migrate:up
-- FR-AN5: the researcher role reaches the marts schema, where it can read only the
-- small-cell-suppressed researcher views (granted by the dbt project on each build), and no
-- table: the schema's default privileges give marts tables to analyst only.
GRANT USAGE ON SCHEMA marts TO researcher;

-- migrate:down
REVOKE USAGE ON SCHEMA marts FROM researcher;
