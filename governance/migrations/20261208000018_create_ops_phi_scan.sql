-- migrate:up
-- The PHI leak scan (FR-DE5, DQ-08): every run's totals, the planted PHI scored against the
-- truth, and the findings per column and detector. Counts only, never the values found, so it
-- lives in ops with the other run metrics (engineer only).
SET LOCAL ROLE engineer;

CREATE TABLE ops.phi_scan (
    run_id                    text PRIMARY KEY,
    columns_scanned           integer NOT NULL CHECK (columns_scanned >= 0),
    values_scanned            bigint NOT NULL CHECK (values_scanned >= 0),
    findings                  bigint NOT NULL CHECK (findings >= 0),
    planted_values            integer NOT NULL CHECK (planted_values >= 0),
    planted_found             integer NOT NULL CHECK (planted_found BETWEEN 0 AND planted_values),
    planted_in_dropped_notes  integer NOT NULL CHECK (planted_in_dropped_notes >= 0),
    planted_missing_notes     integer NOT NULL CHECK (planted_missing_notes >= 0),
    planted_by_kind           jsonb NOT NULL CHECK (jsonb_typeof(planted_by_kind) = 'object'),
    dq08_passed               boolean GENERATED ALWAYS AS (findings = 0 AND planted_found = 0) STORED,
    scanned_at                timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE ops.phi_scan IS
    'Every PHI leak scan of deid, cdm and marts (FR-DE5). DQ-08: no finding and no planted value found.';
COMMENT ON COLUMN ops.phi_scan.findings IS
    'Distinct values in which a detector found something, summed over columns and detectors.';
COMMENT ON COLUMN ops.phi_scan.planted_found IS
    'Values from truth.injected_phi still in their de-identified note (measurement only; the scan does not read the truth).';
COMMENT ON COLUMN ops.phi_scan.planted_missing_notes IS
    'Planted values whose note is not in deid.document_reference at all (for example, not yet built).';

CREATE TABLE ops.phi_scan_finding (
    run_id        text NOT NULL REFERENCES ops.phi_scan (run_id),
    table_schema  text NOT NULL,
    table_name    text NOT NULL,
    column_name   text NOT NULL,
    detector      text NOT NULL,
    values_found  bigint NOT NULL CHECK (values_found > 0),
    PRIMARY KEY (run_id, table_schema, table_name, column_name, detector)
);
COMMENT ON TABLE ops.phi_scan_finding IS
    'Where a scan found something: distinct values per column and detector. No values are stored.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
DROP TABLE ops.phi_scan_finding;
DROP TABLE ops.phi_scan;
RESET ROLE;
