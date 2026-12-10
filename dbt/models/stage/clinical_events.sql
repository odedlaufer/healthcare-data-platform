-- FR-CDM3, FR-CDM4: every dated clinical record of a person in cdm.person, once per standard
-- concept it maps to, routed to the OMOP table of that concept's domain. An unmapped record
-- goes where its source table says (a laboratory or vital-sign observation to measurement).
-- Dates are UTC, the zone deid shifts them in.
with records as (
    select
        'condition' as source_table, condition_key as record_key, person_key, encounter_key, source,
        code_system, code, code_display, coalesce(onset_at, recorded_at) as start_at,
        abatement_at as end_at, category_code,
        null::double precision as value_number, null::text as value_unit,
        null::text as value_unit_code, null::text as value_text
    from {{ source('deid', 'condition') }}
    union all
    select
        'procedure', procedure_key, person_key, encounter_key, source, code_system, code,
        code_display, performed_start, performed_end, null, null, null, null, null
    from {{ source('deid', 'procedure') }}
    union all
    select
        'observation', observation_key, person_key, encounter_key, source, code_system, code,
        code_display, effective_at, null, category_code, value_number, value_unit,
        value_unit_code, coalesce(value_text, value_code_display)
    from {{ source('deid', 'observation') }}
    union all
    select
        'medication_request', medication_request_key, person_key, encounter_key, source,
        medication_system, medication_code, medication_display, authored_at, null, null, null,
        null, null, null
    from {{ source('deid', 'medication_request') }}
    union all
    select
        'immunization', immunization_key, person_key, encounter_key, source, vaccine_system,
        vaccine_code, vaccine_display, occurrence_at, null, null, null, null, null, null
    from {{ source('deid', 'immunization') }}
),

routed as (
    select
        records.*,
        persons.person_id,
        visits.visit_occurrence_id,
        details.visit_detail_id,
        coalesce(codes.source_concept_id, 0) as source_concept_id,
        coalesce(codes.concept_id, 0) as concept_id,
        coalesce(codes.licence_restricted, false) as licence_restricted,
        case
            when codes.concept_id <> 0 then codes.domain_id
            when records.source_table = 'condition' then 'Condition'
            when records.source_table = 'procedure' then 'Procedure'
            when records.source_table in ('medication_request', 'immunization') then 'Drug'
            when records.category_code in ('laboratory', 'vital-signs') then 'Measurement'
            else 'Observation'
        end as domain_id
    from records
    inner join {{ ref('person_id_map') }} as persons using (person_key)
    inner join {{ ref('person') }} as cdm_persons on cdm_persons.person_id = persons.person_id
    left join {{ ref('visit_id_map') }} as visit_ids using (encounter_key)
    left join {{ ref('visit_occurrence') }} as visits
        on visits.visit_occurrence_id = visit_ids.visit_occurrence_id
    left join {{ ref('visit_detail') }} as details
        on details.visit_detail_id = visit_ids.visit_detail_id
    left join {{ ref('source_code_map') }} as codes
        on codes.source_table = records.source_table
        and codes.code_system is not distinct from records.code_system
        and codes.code is not distinct from records.code
    where records.start_at is not null
)

select
    routed.*,
    case domain_id
        when 'Condition' then 'condition_occurrence'
        when 'Procedure' then 'procedure_occurrence'
        when 'Drug' then 'drug_exposure'
        when 'Measurement' then 'measurement'
        else 'observation'
    end as cdm_table,
    (start_at at time zone 'UTC')::date as start_date,
    (start_at at time zone 'UTC') as start_datetime,
    (end_at at time zone 'UTC')::date as end_date,
    (end_at at time zone 'UTC') as end_datetime
from routed
