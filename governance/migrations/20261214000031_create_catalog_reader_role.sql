-- migrate:up
-- GOV-7: what the catalog's ingestion login may do in the warehouse. OpenMetadata reads the
-- structure of the warehouse (schemas, tables, views, columns, comments, view definitions)
-- from the system catalogs, which need no privilege on the objects themselves. So the role
-- may connect, and nothing more: it enters no schema and reads no row (ADR-016). The login,
-- catalog_ingest, is a member (governance/postgres/init_openmetadata_db.sh).
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'catalog_reader') THEN
        CREATE ROLE catalog_reader NOLOGIN;
    END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO catalog_reader', current_database());
END $$;
COMMENT ON ROLE catalog_reader IS 'Catalog ingestion (GOV-7): connects and reads the system catalogs only; no schema, no rows (ADR-016).';

-- migrate:down
DO $$ BEGIN
    EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM catalog_reader', current_database());
END $$;
-- Roles belong to the cluster: catalog_reader is left in place.
