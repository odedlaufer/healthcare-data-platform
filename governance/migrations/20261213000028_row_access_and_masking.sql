-- migrate:up
-- GOV-2: row-level security by source (each source is one provider's care site) on the deid
-- zone and the OMOP CDM, for the roles that are configured; GOV-3: masking views over the
-- de-identified person and notes, for every role but the steward (ADR-015).
SET LOCAL ROLE engineer;

-- A role listed here (or a member of one) sees only rows of its sources; a role not listed
-- sees every row. The engineer owns the tables and is not subject to these policies.
CREATE TABLE ops.row_access (
    role_name name NOT NULL,
    source    text NOT NULL CHECK (source IN ('hospital_a', 'clinic_b', 'mimic')),
    PRIMARY KEY (role_name, source)
);
COMMENT ON TABLE ops.row_access IS
    'GOV-2: roles restricted to the rows of some sources (care sites). Unlisted roles are not restricted.';

-- The sources a role may see, or NULL when it is not restricted. A policy calls it in a
-- subquery, so it runs once per query, not once per row.
CREATE FUNCTION ops.visible_sources(viewer name) RETURNS text[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
    SELECT CASE
        WHEN count(*) = 0 THEN NULL
        ELSE array_agg(DISTINCT source)
    END
    FROM ops.row_access
    WHERE pg_has_role(viewer, role_name, 'MEMBER')
$$;
-- The roles that read deid or cdm evaluate the policies, so they call it; they get no table
-- in ops.
REVOKE EXECUTE ON FUNCTION ops.visible_sources(name) FROM PUBLIC;
GRANT USAGE ON SCHEMA ops TO steward, analyst;
GRANT EXECUTE ON FUNCTION ops.visible_sources(name) TO steward, analyst;

-- deid: tables with a source column, and the person by the sources it has records in.
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['encounter', 'condition', 'observation', 'medication_request',
                             'procedure', 'immunization', 'document_reference']
    LOOP
        EXECUTE format('ALTER TABLE deid.%I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format(
            'CREATE POLICY source_rows ON deid.%I FOR SELECT USING ('
            '(SELECT ops.visible_sources(current_user)) IS NULL'
            ' OR source = ANY ((SELECT ops.visible_sources(current_user))::text[]))', t);
    END LOOP;
END $$;
ALTER TABLE deid.person ENABLE ROW LEVEL SECURITY;
CREATE POLICY source_rows ON deid.person FOR SELECT USING (
    (SELECT ops.visible_sources(current_user)) IS NULL
    OR sources && (SELECT ops.visible_sources(current_user)));

-- cdm: care sites by their source; visits by their care site; clinical records by their visit
-- (a record with no visit is hidden from a restricted role); person-level tables by the
-- persons with a visible visit.
ALTER TABLE cdm.care_site ENABLE ROW LEVEL SECURITY;
CREATE POLICY source_rows ON cdm.care_site FOR SELECT USING (
    (SELECT ops.visible_sources(current_user)) IS NULL
    OR care_site_source_value = ANY ((SELECT ops.visible_sources(current_user))::text[]));

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['visit_occurrence', 'visit_detail']
    LOOP
        EXECUTE format('ALTER TABLE cdm.%I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format(
            'CREATE POLICY source_rows ON cdm.%I FOR SELECT USING ('
            '(SELECT ops.visible_sources(current_user)) IS NULL'
            ' OR care_site_id IN (SELECT care_site_id FROM cdm.care_site))', t);
    END LOOP;
    FOREACH t IN ARRAY ARRAY['condition_occurrence', 'drug_exposure', 'procedure_occurrence',
                             'measurement', 'observation', 'device_exposure', 'note']
    LOOP
        EXECUTE format('ALTER TABLE cdm.%I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format(
            'CREATE POLICY source_rows ON cdm.%I FOR SELECT USING ('
            '(SELECT ops.visible_sources(current_user)) IS NULL'
            ' OR visit_occurrence_id IN (SELECT visit_occurrence_id FROM cdm.visit_occurrence))',
            t);
    END LOOP;
    FOREACH t IN ARRAY ARRAY['person', 'observation_period', 'death', 'drug_era',
                             'condition_era', 'specimen']
    LOOP
        EXECUTE format('ALTER TABLE cdm.%I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format(
            'CREATE POLICY source_rows ON cdm.%I FOR SELECT USING ('
            '(SELECT ops.visible_sources(current_user)) IS NULL'
            ' OR person_id IN (SELECT person_id FROM cdm.visit_occurrence))', t);
    END LOOP;
END $$;

-- The example restricted role: an analyst who sees Hospital A only. Roles are created by the
-- migration's own login, not the engineer.
RESET ROLE;
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'analyst_hospital_a') THEN
        CREATE ROLE analyst_hospital_a NOLOGIN IN ROLE analyst;
    END IF;
END $$;
COMMENT ON ROLE analyst_hospital_a IS 'An analyst restricted to Hospital A''s rows (GOV-2, ops.row_access).';
SET LOCAL ROLE engineer;
INSERT INTO ops.row_access (role_name, source) VALUES ('analyst_hospital_a', 'hospital_a');

-- GOV-3: masking views. The de-identified person and notes are read through these by every
-- role but the steward: the ZIP prefix withheld, the birth date to its year, the death date to
-- its month, and the scrubbed note text withheld. The views apply the row policy themselves,
-- because a view reads its tables as its owner, whom the policies do not restrict.
CREATE VIEW deid.person_masked WITH (security_barrier) AS
SELECT
    person_key,
    sources,
    gender,
    CASE WHEN pg_has_role(current_user, 'steward', 'MEMBER') THEN birth_date
         ELSE date_trunc('year', birth_date)::date END AS birth_date,
    aged_90_plus,
    deceased,
    CASE WHEN pg_has_role(current_user, 'steward', 'MEMBER') THEN deceased_at
         ELSE date_trunc('month', deceased_at) END AS deceased_at,
    state,
    CASE WHEN pg_has_role(current_user, 'steward', 'MEMBER') THEN zip3 END AS zip3,
    race_code,
    ethnicity_code
FROM deid.person
WHERE (SELECT ops.visible_sources(current_user)) IS NULL
   OR sources && (SELECT ops.visible_sources(current_user));
COMMENT ON VIEW deid.person_masked IS
    'GOV-3: deid.person for every role but the steward: zip3 withheld, birth date to the year, death date to the month.';

CREATE VIEW deid.document_reference_masked WITH (security_barrier) AS
SELECT
    document_reference_key,
    person_key,
    encounter_key,
    source,
    status,
    type_system,
    type_code,
    type_display,
    content_type,
    document_at,
    CASE WHEN pg_has_role(current_user, 'steward', 'MEMBER') THEN note_text END AS note_text,
    scrub_status,
    scrub_entities
FROM deid.document_reference
WHERE (SELECT ops.visible_sources(current_user)) IS NULL
   OR source = ANY ((SELECT ops.visible_sources(current_user))::text[]);
COMMENT ON VIEW deid.document_reference_masked IS
    'GOV-3: deid.document_reference for every role but the steward: the scrubbed note text withheld.';

REVOKE SELECT ON deid.person, deid.document_reference FROM analyst;
GRANT SELECT ON deid.person_masked, deid.document_reference_masked TO analyst, steward;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
GRANT SELECT ON deid.person, deid.document_reference TO analyst;
DROP VIEW deid.document_reference_masked, deid.person_masked;
DELETE FROM ops.row_access;
DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT schemaname, tablename FROM pg_policies
             WHERE policyname = 'source_rows' AND schemaname IN ('deid', 'cdm')
    LOOP
        EXECUTE format('DROP POLICY source_rows ON %I.%I', r.schemaname, r.tablename);
        EXECUTE format('ALTER TABLE %I.%I DISABLE ROW LEVEL SECURITY', r.schemaname, r.tablename);
    END LOOP;
END $$;
DROP FUNCTION ops.visible_sources(name);
REVOKE USAGE ON SCHEMA ops FROM steward, analyst;
DROP TABLE ops.row_access;
-- Roles belong to the cluster: analyst_hospital_a is left for the role migrations to manage.
RESET ROLE;
