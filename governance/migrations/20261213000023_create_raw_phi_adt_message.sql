-- migrate:up
-- Every ADT message the MLLP listener receives, with what it did with it (FR-ADT2): accepted
-- and published to adt.events, or rejected with a NAK and dead-lettered. The messages identify
-- patients: raw zone, steward read, audited.
SET LOCAL ROLE engineer;

CREATE TABLE raw_phi.adt_message (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    received_at timestamptz NOT NULL,
    control_id  text NOT NULL,
    event_type  text NOT NULL,
    status      text NOT NULL CHECK (status IN ('accepted', 'rejected')),
    reason      text NOT NULL,
    message     text NOT NULL,
    CHECK ((status = 'rejected') = (reason <> ''))
);
CREATE INDEX adt_message_control_id_idx ON raw_phi.adt_message (control_id);
CREATE INDEX adt_message_received_at_idx ON raw_phi.adt_message (received_at);
COMMENT ON TABLE raw_phi.adt_message IS
    'HL7v2 ADT messages as received by the MLLP listener (FR-ADT2), accepted or rejected with the reason. Duplicates are kept: the census consumer is idempotent. Identified: steward only, audited.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
DROP TABLE raw_phi.adt_message;
RESET ROLE;
