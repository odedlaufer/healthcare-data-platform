#!/bin/sh
# Create OpenMetadata's own database and the catalog's ingestion login (GOV-7, ADR-016). Safe
# to run any number of times; re-running also applies rotated passwords. The passwords are
# read from Docker secrets by psql itself, so they never appear in a command line; pgaudit
# redacts them in the audit log.
#
# - openmetadata owns the openmetadata_db database (the catalog's own store) and nothing
#   else. Its statements are not session-audited: they are the catalog's bookkeeping, and
#   they would bury the warehouse's audit trail (ADR-014).
# - catalog_ingest logs in to the healthcare database as a member of catalog_reader, which
#   may connect and read the system catalogs, and nothing more (migration 031).
set -eu

SECRETS_DIR="${SECRETS_DIR:-/run/secrets}"
PGHOST="${PGHOST:-postgres}"
PGUSER="${PGUSER:-hdp_admin}"
PGDATABASE="${PGDATABASE:-healthcare}"
PGPASSWORD="$(cat "$SECRETS_DIR/postgres_password")"
export PGHOST PGUSER PGDATABASE PGPASSWORD

psql -v ON_ERROR_STOP=1 -q \
  -v openmetadata_file="$SECRETS_DIR/openmetadata_db_password" \
  -v ingest_file="$SECRETS_DIR/catalog_ingest_password" <<'SQL'
SET client_min_messages = warning;
\set pw `cat :openmetadata_file`
SELECT format('CREATE ROLE openmetadata LOGIN PASSWORD %L', :'pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'openmetadata') \gexec
ALTER ROLE openmetadata LOGIN PASSWORD :'pw';
ALTER ROLE openmetadata SET pgaudit.log = 'none';
-- OpenMetadata's migrations sort large tables in memory.
ALTER ROLE openmetadata SET work_mem = '20MB';
COMMENT ON ROLE openmetadata IS 'Owner of the OpenMetadata database (the catalog''s own store); no access to the healthcare database.';
SELECT 'CREATE DATABASE openmetadata_db OWNER openmetadata'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'openmetadata_db') \gexec
REVOKE ALL ON DATABASE openmetadata_db FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE openmetadata_db TO openmetadata;

\set pw `cat :ingest_file`
SELECT format('CREATE ROLE catalog_ingest LOGIN PASSWORD %L', :'pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'catalog_ingest') \gexec
ALTER ROLE catalog_ingest LOGIN INHERIT PASSWORD :'pw';
GRANT catalog_reader TO catalog_ingest;
COMMENT ON ROLE catalog_ingest IS 'The catalog''s ingestion login: catalog_reader only (the warehouse''s structure, no rows; GOV-7).';
SQL

# The migrations need pg_trgm; it is created by the admin, so openmetadata needs no superuser.
psql -v ON_ERROR_STOP=1 -q -d openmetadata_db -c 'SET client_min_messages = warning' -c 'CREATE EXTENSION IF NOT EXISTS pg_trgm'

echo "openmetadata database and catalog login ready"
