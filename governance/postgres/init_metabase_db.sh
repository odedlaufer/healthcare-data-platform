#!/bin/sh
# Create Metabase's application database and the census dashboard's read-only login (FR-ADT5,
# FR-AN6). Safe to run any number of times; re-running also applies rotated passwords. The
# passwords are read from Docker secrets by psql itself, so they never appear in a command
# line; pgaudit redacts them in the audit log.
#
# - metabase owns the metabase database (Metabase's own settings) and nothing else.
# - Each dashboard logs in to the healthcare database as a member of one narrow role:
#   census_dashboard in census_viewer (census counts), research_dashboard in researcher (the
#   suppressed marts views), quality_dashboard in quality_viewer (run histories in ops) and
#   governance_dashboard in audit_viewer (audit counts). None reaches person-level data.
set -eu

SECRETS_DIR="${SECRETS_DIR:-/run/secrets}"
PGHOST="${PGHOST:-postgres}"
PGUSER="${PGUSER:-hdp_admin}"
PGDATABASE="${PGDATABASE:-healthcare}"
PGPASSWORD="$(cat "$SECRETS_DIR/postgres_password")"
export PGHOST PGUSER PGDATABASE PGPASSWORD

psql -v ON_ERROR_STOP=1 -q \
  -v metabase_file="$SECRETS_DIR/metabase_db_password" \
  -v census_file="$SECRETS_DIR/census_dashboard_password" \
  -v research_file="$SECRETS_DIR/research_dashboard_password" \
  -v quality_file="$SECRETS_DIR/quality_dashboard_password" \
  -v governance_file="$SECRETS_DIR/governance_dashboard_password" <<'SQL'
SET client_min_messages = warning;
\set pw `cat :metabase_file`
SELECT format('CREATE ROLE metabase LOGIN PASSWORD %L', :'pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase') \gexec
ALTER ROLE metabase LOGIN PASSWORD :'pw';
COMMENT ON ROLE metabase IS 'Owner of the Metabase application database; no access to the healthcare database.';
SELECT 'CREATE DATABASE metabase OWNER metabase'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'metabase') \gexec
REVOKE ALL ON DATABASE metabase FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE metabase TO metabase;

\set pw `cat :census_file`
SELECT format('CREATE ROLE census_dashboard LOGIN PASSWORD %L', :'pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'census_dashboard') \gexec
ALTER ROLE census_dashboard LOGIN INHERIT PASSWORD :'pw';
GRANT census_viewer TO census_dashboard;
COMMENT ON ROLE census_dashboard IS 'Metabase''s login for a dashboard: census_viewer only (census counts, FR-ADT5).';

\set pw `cat :research_file`
SELECT format('CREATE ROLE research_dashboard LOGIN PASSWORD %L', :'pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'research_dashboard') \gexec
ALTER ROLE research_dashboard LOGIN INHERIT PASSWORD :'pw';
GRANT researcher TO research_dashboard;
COMMENT ON ROLE research_dashboard IS 'Metabase''s login for a dashboard: researcher only (suppressed marts views, FR-AN5).';

\set pw `cat :quality_file`
SELECT format('CREATE ROLE quality_dashboard LOGIN PASSWORD %L', :'pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'quality_dashboard') \gexec
ALTER ROLE quality_dashboard LOGIN INHERIT PASSWORD :'pw';
GRANT quality_viewer TO quality_dashboard;
COMMENT ON ROLE quality_dashboard IS 'Metabase''s login for a dashboard: quality_viewer only (data-quality run histories, FR-AN6).';

\set pw `cat :governance_file`
SELECT format('CREATE ROLE governance_dashboard LOGIN PASSWORD %L', :'pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'governance_dashboard') \gexec
ALTER ROLE governance_dashboard LOGIN INHERIT PASSWORD :'pw';
GRANT audit_viewer TO governance_dashboard;
COMMENT ON ROLE governance_dashboard IS 'Metabase''s login for a dashboard: audit_viewer only (audit counts, FR-AN6).';

SQL

echo "metabase database and dashboard logins ready"
