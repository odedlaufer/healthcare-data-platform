#!/bin/sh
# Create the local secrets that are missing (SEC-1). Secrets live only in .env: mode 600,
# git-ignored, and blocked from commits by a pre-commit hook. An existing value is never
# changed, so running this again is always safe. Values still in the legacy secrets/
# directory are carried over, so a stack that is already initialised keeps its passwords.
set -eu

ENV_FILE="${ENV_FILE:-.env}"
LEGACY_DIR="${LEGACY_DIR:-secrets}"

umask 077
touch "$ENV_FILE"
chmod 600 "$ENV_FILE"

hex() { openssl rand -hex "$1" | tr -d '\n'; }
fernet_key() { openssl rand -base64 32 | tr -d '\n' | tr '+/' '-_'; }
# OpenMetadata's password policy wants an upper-case letter, a lower-case letter, a digit and
# one of its special characters, in 8 to 56 characters.
catalog_password() { printf 'Hdp@%s' "$(hex 20)"; }

# Print the legacy secret file's value; fail if there is none.
legacy() {
  [ -s "$LEGACY_DIR/$1" ] || return 1
  tr -d '\n' < "$LEGACY_DIR/$1"
}

legacy_admin_password() {
  [ -s "$LEGACY_DIR/airflow_admin_passwords.json" ] || return 1
  sed -n 's/.*"admin": *"\([^"]*\)".*/\1/p' "$LEGACY_DIR/airflow_admin_passwords.json"
}

# ensure KEY COMMAND...: append KEY=<output of COMMAND> unless KEY is already set.
ensure() {
  key="$1"
  shift
  grep -q "^$key=" "$ENV_FILE" && return 0
  value="$("$@")"
  [ -n "$value" ] || { echo "could not produce a value for $key" >&2; exit 1; }
  printf '%s=%s\n' "$key" "$value" >> "$ENV_FILE"
  echo "added $key to $ENV_FILE"
}

postgres_password() { legacy postgres_password || hex 32; }
s3_access_key() { legacy s3_access_key || hex 16; }
s3_secret_key() { legacy s3_secret_key || hex 32; }
airflow_db_password() { legacy airflow_db_password || hex 32; }
airflow_fernet_key() { legacy airflow_fernet_key || fernet_key; }
airflow_api_secret_key() { legacy airflow_api_secret_key || hex 32; }
airflow_jwt_secret() { legacy airflow_jwt_secret || hex 32; }
airflow_admin_password() { legacy_admin_password || hex 16; }
hapi_db_password() { legacy hapi_db_password || hex 32; }
deid_hmac_key() { hex 32; }
ohdsi_job_token() { hex 32; }
rabbitmq_password() { hex 24; }
metabase_db_password() { hex 32; }
metabase_encryption_key() { hex 32; }
metabase_admin_password() { hex 16; }
census_dashboard_password() { hex 32; }
research_dashboard_password() { hex 32; }
quality_dashboard_password() { hex 32; }
governance_dashboard_password() { hex 32; }
openmetadata_db_password() { hex 32; }
openmetadata_fernet_key() { fernet_key; }
openmetadata_admin_password() { catalog_password; }
catalog_ingest_password() { hex 32; }

# The key pair that signs OpenMetadata's tokens (its bundled pair is public), as base64 DER.
# The two halves are created together: one without the other would never verify.
ensure_jwt_keys() {
  has_private=0
  has_public=0
  grep -q '^OPENMETADATA_JWT_PRIVATE_KEY=' "$ENV_FILE" && has_private=1
  grep -q '^OPENMETADATA_JWT_PUBLIC_KEY=' "$ENV_FILE" && has_public=1
  [ "$has_private$has_public" = 11 ] && return 0
  if [ "$has_private$has_public" != 00 ]; then
    echo "only one half of the OpenMetadata key pair is in $ENV_FILE: remove it and run again" >&2
    exit 1
  fi
  pem="$(openssl genrsa 2048 2>/dev/null)"
  private="$(printf '%s\n' "$pem" | openssl pkcs8 -topk8 -nocrypt -outform DER | openssl base64 -A)"
  public="$(printf '%s\n' "$pem" | openssl rsa -pubout -outform DER 2>/dev/null | openssl base64 -A)"
  { [ -n "$private" ] && [ -n "$public" ]; } || { echo "could not create the OpenMetadata key pair" >&2; exit 1; }
  printf 'OPENMETADATA_JWT_PRIVATE_KEY=%s\nOPENMETADATA_JWT_PUBLIC_KEY=%s\n' "$private" "$public" >> "$ENV_FILE"
  echo "added OPENMETADATA_JWT_PRIVATE_KEY and OPENMETADATA_JWT_PUBLIC_KEY to $ENV_FILE"
}

ensure POSTGRES_PASSWORD postgres_password
ensure S3_ACCESS_KEY s3_access_key
ensure S3_SECRET_KEY s3_secret_key
ensure AIRFLOW_DB_PASSWORD airflow_db_password
ensure AIRFLOW_FERNET_KEY airflow_fernet_key
ensure AIRFLOW_API_SECRET_KEY airflow_api_secret_key
ensure AIRFLOW_JWT_SECRET airflow_jwt_secret
ensure AIRFLOW_ADMIN_PASSWORD airflow_admin_password
ensure HAPI_DB_PASSWORD hapi_db_password
ensure DEID_HMAC_KEY deid_hmac_key
ensure OHDSI_JOB_TOKEN ohdsi_job_token
ensure RABBITMQ_PASSWORD rabbitmq_password
ensure METABASE_DB_PASSWORD metabase_db_password
ensure METABASE_ENCRYPTION_KEY metabase_encryption_key
ensure METABASE_ADMIN_PASSWORD metabase_admin_password
ensure CENSUS_DASHBOARD_PASSWORD census_dashboard_password
ensure RESEARCH_DASHBOARD_PASSWORD research_dashboard_password
ensure QUALITY_DASHBOARD_PASSWORD quality_dashboard_password
ensure GOVERNANCE_DASHBOARD_PASSWORD governance_dashboard_password
ensure OPENMETADATA_DB_PASSWORD openmetadata_db_password
ensure OPENMETADATA_FERNET_KEY openmetadata_fernet_key
ensure OPENMETADATA_ADMIN_PASSWORD openmetadata_admin_password
ensure CATALOG_INGEST_PASSWORD catalog_ingest_password
ensure_jwt_keys
