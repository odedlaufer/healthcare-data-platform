-- migrate:up
-- Migration 028 creates analyst_hospital_a in the analyst role only when the role is missing.
-- Roles belong to the cluster and survive a rollback, but analyst is dropped and re-created by
-- migration 002, which loses the membership: after a full rollback and re-apply (the
-- governance workflow, PRD 8.4) the restricted analyst could not even enter cdm. Granting the
-- membership here, every time, keeps it.
GRANT analyst TO analyst_hospital_a;

-- migrate:down
-- The membership is migration 028's; nothing to undo here.
SELECT 1;
