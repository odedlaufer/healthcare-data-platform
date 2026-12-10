-- cdm.observation (FR-CDM2): records whose standard concept is an observation, unmapped
-- observations outside laboratory and vital signs, and the domains this CDM has no table for.
-- Units as in measurement: NULL with no unit, 0 for a unit that does not map.
select
    row_number() over (order by events.source_table, events.record_key, events.concept_id)::integer
        as observation_id,
    events.person_id,
    events.concept_id as observation_concept_id,
    events.start_date as observation_date,
    events.start_datetime as observation_datetime,
    32817 as observation_type_concept_id,
    events.value_number::numeric as value_as_number,
    left(events.value_text, 60)::varchar(60) as value_as_string,
    null::integer as value_as_concept_id,
    null::integer as qualifier_concept_id,
    case
        when coalesce(events.value_unit_code, events.value_unit) is null then null
        else coalesce(units.concept_id, 0)
    end as unit_concept_id,
    null::integer as provider_id,
    events.visit_occurrence_id,
    null::integer as visit_detail_id,
    left(events.code, 50)::varchar(50) as observation_source_value,
    events.source_concept_id as observation_source_concept_id,
    left(events.value_unit, 50)::varchar(50) as unit_source_value,
    null::varchar(50) as qualifier_source_value,
    left(events.value_text, 50)::varchar(50) as value_source_value,
    null::integer as observation_event_id,
    null::integer as obs_event_field_concept_id
from {{ ref('clinical_events') }} as events
left join {{ source('vocab', 'concept') }} as units
    on units.vocabulary_id = 'UCUM'
    and units.concept_code = coalesce(events.value_unit_code, events.value_unit)
    and units.standard_concept = 'S'
where events.cdm_table = 'observation'
