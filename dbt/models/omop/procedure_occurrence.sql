-- cdm.procedure_occurrence (FR-CDM2): clinical records whose standard concept is a procedure.
select
    row_number() over (order by source_table, record_key, concept_id)::integer as procedure_occurrence_id,
    person_id,
    concept_id as procedure_concept_id,
    start_date as procedure_date,
    start_datetime as procedure_datetime,
    end_date as procedure_end_date,
    end_datetime as procedure_end_datetime,
    32817 as procedure_type_concept_id,
    0 as modifier_concept_id,
    null::integer as quantity,
    null::integer as provider_id,
    visit_occurrence_id,
    null::integer as visit_detail_id,
    left(code, 50)::varchar(50) as procedure_source_value,
    source_concept_id as procedure_source_concept_id,
    null::varchar(50) as modifier_source_value
from {{ ref('clinical_events') }}
where cdm_table = 'procedure_occurrence'
