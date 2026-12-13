# ADR-014: The audit trail is read from Postgres's JSON log, through Postgres

- Status: Accepted
- Date: 2026-12-13
- Relates to: GOV-4 to GOV-6, CH-5, ADR-002

## Context

pgaudit writes its entries to the Postgres server log, not to a table. GOV-5 wants them in
`audit.events` daily, and GOV-6 wants an alert for access to identified data outside the
steward role or a DAG run. A refused query (CH-5) is not a pgaudit entry at all: it is an
ERROR with SQLSTATE 42501 in the same log.

## Decision

- Postgres writes its log as JSON lines too (`log_destination=stderr,jsonlog`, through the
  logging collector, in UTC), so each entry has its user, database, application name and
  SQLSTATE as fields, not text to parse.
- `audit.load` reads the lines each file has gained through Postgres itself (`pg_ls_logdir`,
  `pg_read_binary_file`, as the admin): no log volume is mounted anywhere else. It keeps
  pgaudit entries, refused access (42501) and failed logins (class 28), and remembers how far
  it has read each file.
- Every platform connection says what it is: hdp_env sets `PGAPPNAME` to
  `airflow/<dag>/<task>` in an Airflow task and `hdp/<module>` for a platform tool.
- Alerts (GOV-6): a read or write of raw_phi or mpi by a login outside the steward role, from
  a client that is neither `airflow/...` nor `hdp/...`; every refused access; every failed
  login. The audit_load DAG runs daily; `make audit-load` runs it at once.
- `audit.events` keeps statements, which can hold identifying values, so only the steward
  and the engineer read it; the governance dashboard reads two count views.

## Consequences

- The application name is set by the client, so it marks the platform's own access; it is not
  proof of identity. One login per DAG (PRD 7.1, "separate service accounts per DAG") would
  make the rule rest on the login instead; until then, the platform runs as the admin login.
- Platform tools run by hand on the host (`make deid-build`) count as pipeline access, by
  their `hdp/` name; an interactive `psql` session reading raw_phi is alerted.
- With the logging collector on, `docker logs postgres` no longer shows the server log; the
  files are in the data volume's `log/` folder.
