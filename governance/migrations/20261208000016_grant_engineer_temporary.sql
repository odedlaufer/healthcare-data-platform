-- migrate:up
-- The engineer role builds the zones, and de-identification joins through temporary tables
-- (record keys computed outside the database, dropped at commit). Only engineer gets
-- TEMPORARY back; every other role stays without it, as Phase 0 set for PUBLIC.
DO $$
BEGIN
  EXECUTE format('GRANT TEMPORARY ON DATABASE %I TO engineer', current_database());
END
$$;

-- migrate:down
DO $$
BEGIN
  EXECUTE format('REVOKE TEMPORARY ON DATABASE %I FROM engineer', current_database());
END
$$;
