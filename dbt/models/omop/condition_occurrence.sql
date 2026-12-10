-- cdm.condition_occurrence (FR-CDM2): clinical records whose standard concept is a condition.
select
    row_number() over (order by source_table, record_key, concept_id)::integer as condition_occurrence_id,
    person_id,
    concept_id as condition_concept_id,
    start_date as condition_start_date,
    start_datetime as condition_start_datetime,
    end_date as condition_end_date,
    end_datetime as condition_end_datetime,
    32817 as condition_type_concept_id,
    null::integer as condition_status_concept_id,
    null::varchar(20) as stop_reason,
    null::integer as provider_id,
    visit_occurrence_id,
    null::integer as visit_detail_id,
    left(code, 50)::varchar(50) as condition_source_value,
    source_concept_id as condition_source_concept_id,
    null::varchar(50) as condition_status_source_value
from {{ ref('clinical_events') }}
where cdm_table = 'condition_occurrence'
