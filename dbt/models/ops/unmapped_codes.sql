-- FR-CDM5: every source code that maps to no standard concept, with how many records use it
-- and why, for review (DQ-11). Codes and counts only.
select
    events.source,
    events.source_table,
    events.cdm_table,
    events.code_system,
    events.code,
    max(events.code_display) as code_display,
    codes.vocabulary_id,
    case
        when codes.licence_restricted then 'licence-restricted vocabulary (ADR-009)'
        when events.code_system like 'http://mimic.mit.edu/%' and codes.vocabulary_id is null
            then 'not in the OHDSI MIMIC mapping'
        when codes.vocabulary_id is null then 'no vocabulary for the code system'
        when coalesce(codes.source_concept_id, 0) = 0 then 'code not in the vocabulary'
        else 'no standard concept'
    end as reason,
    count(*) as records
from {{ ref('clinical_events') }} as events
left join {{ ref('source_code_map') }} as codes
    on codes.source_table = events.source_table
    and codes.code_system is not distinct from events.code_system
    and codes.code is not distinct from events.code
where events.concept_id = 0
group by events.source, events.source_table, events.cdm_table, events.code_system, events.code,
    codes.vocabulary_id, codes.source_concept_id, codes.licence_restricted
