{{ config(grants={'select': ['quality_viewer']}) }}
-- DQ-11: the share of records mapped to a standard concept, per source and OMOP table. The
-- Phase 4 gate needs 98% everywhere, for Synthea (hospital_a) and MIMIC alike. Records coded
-- only in a paid vocabulary that ADR-005 keeps out (ADA CDT, CPT4) are counted apart and left
-- out of the rate (ADR-009); they stay at concept 0 and are listed in ops.unmapped_codes.
-- gated: the source is one DQ-11 blocks publishing on (var dq11_gated_sources, ADR-010);
-- the others are measured and reported the same way. The data-quality dashboard's role reads
-- it (FR-AN6, migration 029).
select
    source,
    cdm_table,
    source in ({% for s in var('dq11_gated_sources') %}'{{ s }}'{% if not loop.last %}, {% endif %}{% endfor %}) as gated,
    count(*) as records,
    count(*) filter (where licence_restricted) as licence_restricted,
    count(*) filter (where concept_id <> 0) as mapped,
    round(
        count(*) filter (where concept_id <> 0)::numeric
        / nullif(count(*) filter (where not licence_restricted), 0),
        4
    ) as rate
from {{ ref('clinical_events') }}
group by source, cdm_table, gated
