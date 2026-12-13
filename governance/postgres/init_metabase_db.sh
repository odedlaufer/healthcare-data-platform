#!/bin/sh
# Create Metabase's application database and the census dashboard's read-only login (FR-ADT5,
# FR-AN6). Safe to run any number of times; re-running also applies rotated passwords. The
# passwords are read from Docker secrets by psql itself, so they never appear in a command
# line; pgaudit redacts them in the audit log.
#
# - metabase owns the metabase database (Metabase's own settings) and nothing else.
# - census_dashboard logs in to the healthcare database as a member of census_viewer, so it
#   reads the census count views and nothing else (no person_key, no bed or visit).
set -eu

SECRETS_DIR="${SECRETS_DIR:-/run/secrets}"
PGHOST="${PGHOST:-postgres}"
PGUSER="${PGUSER:-hdp_admin}"
PGDATABASE="${PGDATABASE:-healthcare}"
PGPASSWORD="$(cat "$SECRETS_DIR/postgres_password")"
export PGHOST PGUSER PGDATABASE PGPASSWORD

psql -v ON_ERROR_STOP=1 -q \
  -v metabase_file="$SECRETS_DIR/metabase_db_password" \
  -v dashboard_file="$SECRETS_DIR/census_dashboard_password" <<'SQL'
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

\set pw `cat :dashboard_file`
SELECT format('CREATE ROLE census_dashboard LOGIN PASSWORD %L', :'pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'census_dashboard') \gexec
ALTER ROLE census_dashboard LOGIN INHERIT PASSWORD :'pw';
GRANT census_viewer TO census_dashboard;
COMMENT ON ROLE census_dashboard IS 'Metabase''s login for the census dashboard: census_viewer only (counts, FR-ADT5).';
SQL

echo "metabase database and census_dashboard login ready"
