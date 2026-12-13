-- migrate:up
-- FR-AN6: what the data-quality and governance dashboards may read. Each dashboard logs in as
-- a member of one of these roles (governance/postgres/init_metabase_db.sh), so Metabase never
-- holds a login that reaches identified or person-level data.
-- - quality_viewer: the data-quality history in ops (DQD, matching, PHI scans, census checks,
--   and the mapping rate, which the dbt project grants on each build). Counts only.
-- - audit_viewer: the two audit count views; never audit.events, whose statements can hold
--   identifying values.
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'quality_viewer') THEN
        CREATE ROLE quality_viewer NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'audit_viewer') THEN
        CREATE ROLE audit_viewer NOLOGIN;
    END IF;
END $$;
COMMENT ON ROLE quality_viewer IS 'Data-quality dashboard: run histories in ops, counts only (FR-AN6).';
COMMENT ON ROLE audit_viewer IS 'Governance dashboard: audit count views only (FR-AN6, GOV-5).';
DO $$ BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO quality_viewer, audit_viewer', current_database());
END $$;

SET LOCAL ROLE engineer;
GRANT USAGE ON SCHEMA ops TO quality_viewer;
GRANT SELECT ON ops.dqd_run, ops.match_score, ops.phi_scan, ops.census_check TO quality_viewer;
GRANT USAGE ON SCHEMA audit TO audit_viewer;
GRANT SELECT ON audit.identified_access_by_day, audit.alerts_by_day TO audit_viewer;
RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
REVOKE SELECT ON audit.identified_access_by_day, audit.alerts_by_day FROM audit_viewer;
REVOKE USAGE ON SCHEMA audit FROM audit_viewer;
REVOKE SELECT ON ops.dqd_run, ops.match_score, ops.phi_scan, ops.census_check FROM quality_viewer;
REVOKE USAGE ON SCHEMA ops FROM quality_viewer;
RESET ROLE;
-- Roles belong to the cluster: quality_viewer and audit_viewer are left in place.
