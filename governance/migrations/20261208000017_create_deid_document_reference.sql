-- migrate:up
-- Clinical notes in the de-identified zone (FR-DE4): the DocumentReference records of every
-- golden person, keyed and date-shifted like the other deid tables, with the note text
-- scrubbed by Presidio and the deterministic detectors. Analyst and steward read through
-- deid's default privileges.
SET LOCAL ROLE engineer;

CREATE TABLE deid.document_reference (
    document_reference_key  bigint PRIMARY KEY,
    person_key              text NOT NULL REFERENCES deid.person (person_key),
    encounter_key           bigint,
    source                  text NOT NULL,
    status                  text,
    type_system             text,
    type_code               text,
    type_display            text,
    content_type            text,
    document_at             timestamptz,
    note_text               text,
    scrub_status            text NOT NULL CHECK (scrub_status IN ('scrubbed', 'dropped', 'empty')),
    scrub_entities          jsonb NOT NULL CHECK (jsonb_typeof(scrub_entities) = 'object'),
    CHECK ((scrub_status = 'scrubbed') = (note_text IS NOT NULL))
);
CREATE INDEX deid_document_reference_person_idx ON deid.document_reference (person_key);
COMMENT ON TABLE deid.document_reference IS
    'Clinical notes, scrubbed (FR-DE4). Filled by make deid-notes after make deid-build, which empties it.';
COMMENT ON COLUMN deid.document_reference.note_text IS
    'Scrubbed text: every finding replaced by its entity type (<PERSON>, <DATE_TIME>...), ages over 89 by 90+. NULL when dropped or empty.';
COMMENT ON COLUMN deid.document_reference.scrub_status IS
    'scrubbed; dropped: the deterministic detectors still found something after scrubbing, so the text is withheld; empty: no text.';
COMMENT ON COLUMN deid.document_reference.scrub_entities IS
    'Findings replaced, by entity type: {entity: count}. Counts only.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
DROP TABLE deid.document_reference;
RESET ROLE;
