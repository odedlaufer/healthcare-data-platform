-- migrate:up
-- Runbook: re-identification on legal request (steward only). Every re-identification is
-- recorded here by deid.reidentify, in the same transaction as the lookup: the case, who asked,
-- who approved, which pseudonym, how many source records were disclosed. The steward writes
-- it (and nobody can change or delete a record); the governance dashboard's role reads it.
SET LOCAL ROLE engineer;
CREATE TABLE audit.reidentification (
    reidentification_id  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_ref             text NOT NULL CHECK (length(case_ref) > 0),
    requested_by         text NOT NULL CHECK (length(requested_by) > 0),
    approved_by          text NOT NULL CHECK (length(approved_by) > 0),
    person_source_value  text NOT NULL CHECK (person_source_value ~ '^[0-9a-f]{32}$'),
    records_disclosed    integer NOT NULL CHECK (records_disclosed >= 0),
    done_by              text NOT NULL DEFAULT session_user,
    done_at              timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE audit.reidentification IS
    'Re-identifications on legal request (runbook): case, requester, approver, the CDM person''s pseudonym and the source records disclosed. Steward inserts; nobody updates or deletes.';
GRANT SELECT, INSERT ON audit.reidentification TO steward;
GRANT SELECT ON audit.reidentification TO audit_viewer;
RESET ROLE;

-- migrate:down
DROP TABLE IF EXISTS audit.reidentification;
