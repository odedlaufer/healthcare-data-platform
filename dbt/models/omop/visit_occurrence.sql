-- cdm.visit_occurrence (FR-CDM2): every top-level de-identified encounter with a start time.
-- An ED or ICU stay that is part of it is a visit_detail (ADR-011), and the visit spans its
-- details: an admission through the ED starts in the ED. The visit concept comes from the kind
-- of encounter where the source names one (MIMIC's identifier systems; a hospital admission
-- with an ED stay is 262), else from the encounter class. Dates and times are UTC, the zone
-- deid shifts them in. An encounter with no end ends when it starts.
with spans as (
    select
        ids.visit_occurrence_id,
        min(encounters.start_at) as start_at,
        max(coalesce(encounters.end_at, encounters.start_at)) as end_at,
        bool_or(
            ids.depth > 0 and regexp_replace(encounters.identifier_system, '^.*/', '') = 'encounter-ed'
        ) as through_ed
    from {{ ref('visit_id_map') }} as ids
    inner join {{ source('deid', 'encounter') }} as encounters using (encounter_key)
    where encounters.start_at is not null
    group by ids.visit_occurrence_id
)

select
    ids.visit_occurrence_id,
    persons.person_id,
    coalesce(
        case when kinds.identifier_kind = 'encounter-hosp' and spans.through_ed then 262 end,
        kinds.visit_concept_id,
        concepts.concept_id,
        0
    ) as visit_concept_id,
    (spans.start_at at time zone 'UTC')::date as visit_start_date,
    (spans.start_at at time zone 'UTC') as visit_start_datetime,
    (spans.end_at at time zone 'UTC')::date as visit_end_date,
    (spans.end_at at time zone 'UTC') as visit_end_datetime,
    32817 as visit_type_concept_id,
    providers.provider_id,
    care_sites.care_site_id,
    encounters.class_code::varchar(50) as visit_source_value,
    0 as visit_source_concept_id,
    null::integer as admitted_from_concept_id,
    null::varchar(50) as admitted_from_source_value,
    null::integer as discharged_to_concept_id,
    null::varchar(50) as discharged_to_source_value,
    null::integer as preceding_visit_occurrence_id
from {{ source('deid', 'encounter') }} as encounters
inner join {{ ref('visit_id_map') }} as ids using (encounter_key)
inner join spans using (visit_occurrence_id)
inner join {{ ref('person_id_map') }} as persons using (person_key)
inner join {{ ref('person') }} as person_rows on person_rows.person_id = persons.person_id
left join {{ ref('omop_encounter_kinds') }} as kinds
    on kinds.identifier_kind = regexp_replace(encounters.identifier_system, '^.*/', '')
left join {{ ref('omop_visit_concepts') }} as concepts on concepts.class_code = encounters.class_code
left join {{ ref('provider_id_map') }} as providers using (practitioner_key)
left join {{ ref('care_site_id_map') }} as care_sites
    on care_sites.source = encounters.source and care_sites.organization_key = encounters.organization_key
where ids.depth = 0 and encounters.start_at is not null
