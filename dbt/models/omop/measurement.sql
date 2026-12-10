-- cdm.measurement (FR-CDM2): laboratory results, vital signs and any record whose standard
-- concept is a measurement. Units map to UCUM concepts by their code, or by the unit as
-- written when the source gives no code (MIMIC); a record with no unit has no unit concept
-- (NULL), and 0 means a unit that does not map.
select
    row_number() over (order by events.source_table, events.record_key, events.concept_id)::integer
        as measurement_id,
    events.person_id,
    events.concept_id as measurement_concept_id,
    events.start_date as measurement_date,
    events.start_datetime as measurement_datetime,
    null::varchar(10) as measurement_time,
    32817 as measurement_type_concept_id,
    null::integer as operator_concept_id,
    events.value_number::numeric as value_as_number,
    null::integer as value_as_concept_id,
    case
        when coalesce(events.value_unit_code, events.value_unit) is null then null
        else coalesce(units.concept_id, 0)
    end as unit_concept_id,
    null::numeric as range_low,
    null::numeric as range_high,
    null::integer as provider_id,
    events.visit_occurrence_id,
    null::integer as visit_detail_id,
    left(events.code, 50)::varchar(50) as measurement_source_value,
    events.source_concept_id as measurement_source_concept_id,
    left(events.value_unit, 50)::varchar(50) as unit_source_value,
    null::integer as unit_source_concept_id,
    left(events.value_text, 50)::varchar(50) as value_source_value,
    null::integer as measurement_event_id,
    null::integer as meas_event_field_concept_id
from {{ ref('clinical_events') }} as events
left join {{ source('vocab', 'concept') }} as units
    on units.vocabulary_id = 'UCUM'
    and units.concept_code = coalesce(events.value_unit_code, events.value_unit)
    and units.standard_concept = 'S'
where events.cdm_table = 'measurement'
