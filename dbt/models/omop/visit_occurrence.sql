-- cdm.visit_occurrence (FR-CDM2): every de-identified encounter with a start time. Dates and
-- times are UTC, the zone deid shifts them in. An encounter with no end ends when it starts.
select
    visits.visit_occurrence_id,
    persons.person_id,
    coalesce(concepts.concept_id, 0) as visit_concept_id,
    (encounters.start_at at time zone 'UTC')::date as visit_start_date,
    (encounters.start_at at time zone 'UTC') as visit_start_datetime,
    (coalesce(encounters.end_at, encounters.start_at) at time zone 'UTC')::date as visit_end_date,
    (coalesce(encounters.end_at, encounters.start_at) at time zone 'UTC') as visit_end_datetime,
    32817 as visit_type_concept_id,
    null::integer as provider_id,
    care_sites.care_site_id,
    encounters.class_code::varchar(50) as visit_source_value,
    0 as visit_source_concept_id,
    null::integer as admitted_from_concept_id,
    null::varchar(50) as admitted_from_source_value,
    null::integer as discharged_to_concept_id,
    null::varchar(50) as discharged_to_source_value,
    null::integer as preceding_visit_occurrence_id
from {{ source('deid', 'encounter') }} as encounters
inner join {{ ref('visit_id_map') }} as visits using (encounter_key)
inner join {{ ref('person_id_map') }} as persons using (person_key)
inner join {{ ref('person') }} as person_rows on person_rows.person_id = persons.person_id
left join {{ ref('omop_visit_concepts') }} as concepts on concepts.class_code = encounters.class_code
left join {{ ref('care_site_id_map') }} as care_sites
    on care_sites.source = encounters.source and care_sites.organization_key = encounters.organization_key
where encounters.start_at is not null
