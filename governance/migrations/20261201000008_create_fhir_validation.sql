-- migrate:up
-- FHIR validation results per run (FR-ING2, DQ-02). Counts, message ids and element paths
-- only: no resource content, so they live in ops with the other run metrics.
SET LOCAL ROLE engineer;

CREATE TABLE ops.fhir_validation (
    source                 text NOT NULL,
    run_id                 text NOT NULL,
    resource_type          text NOT NULL,
    sample_rate            double precision NOT NULL CHECK (sample_rate > 0 AND sample_rate <= 1),
    seed                   bigint NOT NULL,
    exported_lines         bigint NOT NULL CHECK (exported_lines >= 0),
    sampled                bigint NOT NULL CHECK (sampled >= 0 AND sampled <= exported_lines),
    passed                 bigint NOT NULL CHECK (passed >= 0 AND passed <= sampled),
    terminology_unchecked  bigint NOT NULL
        CHECK (terminology_unchecked >= 0 AND terminology_unchecked <= passed),
    pass_rate              double precision GENERATED ALWAYS AS
        (CASE WHEN sampled > 0 THEN passed::double precision / sampled END) STORED,
    validated_at           timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, run_id, resource_type)
);
COMMENT ON TABLE ops.fhir_validation IS
    'HAPI $validate results for a deterministic sample of each run (FR-ING2); DQ-02 needs pass_rate >= 0.99 per type.';
COMMENT ON COLUMN ops.fhir_validation.passed IS
    'Sampled resources with no error except terminology-unchecked ones.';
COMMENT ON COLUMN ops.fhir_validation.terminology_unchecked IS
    'Passed resources whose only errors are on elements whose code system the validator does not have (LOINC, SNOMED CT, RxNorm); checked against the OMOP vocabularies in Phase 4.';

CREATE TABLE ops.fhir_validation_issue (
    source         text NOT NULL,
    run_id         text NOT NULL,
    resource_type  text NOT NULL,
    severity       text NOT NULL CHECK (severity IN ('fatal', 'error', 'warning')),
    issue_code     text NOT NULL,
    message_id     text NOT NULL,
    path           text NOT NULL,
    resources      bigint NOT NULL CHECK (resources > 0),
    issues         bigint NOT NULL CHECK (issues >= resources),
    PRIMARY KEY (source, run_id, resource_type, severity, issue_code, message_id, path),
    FOREIGN KEY (source, run_id, resource_type)
        REFERENCES ops.fhir_validation (source, run_id, resource_type) ON DELETE CASCADE
);
COMMENT ON TABLE ops.fhir_validation_issue IS
    'Validation issues of a run grouped by severity, message id and element path without list indexes (FR-ING2).';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
DROP TABLE ops.fhir_validation_issue;
DROP TABLE ops.fhir_validation;
RESET ROLE;
