-- cdm.visit_detail (FR-CDM2, ADR-011): each encounter with a start time that is part of
-- another (FHIR Encounter.partOf: MIMIC's ED and ICU stays), under its top-level encounter's
-- visit and its parent detail when nested deeper. The concept comes from the kind of encounter
-- (an ICU stay is 32037, Intensive Care), else from the class. Dates and times are UTC.
select
    ids.visit_detail_id,
    visits.person_id,
    coalesce(kinds.visit_detail_concept_id, concepts.concept_id, 0) as visit_detail_concept_id,
    (encounters.start_at at time zone 'UTC')::date as visit_detail_start_date,
    (encounters.start_at at time zone 'UTC') as visit_detail_start_datetime,
    (coalesce(encounters.end_at, encounters.start_at) at time zone 'UTC')::date as visit_detail_end_date,
    (coalesce(encounters.end_at, encounters.start_at) at time zone 'UTC') as visit_detail_end_datetime,
    32817 as visit_detail_type_concept_id,
    providers.provider_id,
    care_sites.care_site_id,
    encounters.class_code::varchar(50) as visit_detail_source_value,
    0 as visit_detail_source_concept_id,
    null::integer as admitted_from_concept_id,
    null::varchar(50) as admitted_from_source_value,
    null::varchar(50) as discharged_to_source_value,
    null::integer as discharged_to_concept_id,
    null::integer as preceding_visit_detail_id,
    parents.visit_detail_id as parent_visit_detail_id,
    ids.visit_occurrence_id
from {{ ref('visit_id_map') }} as ids
inner join {{ source('deid', 'encounter') }} as encounters using (encounter_key)
inner join {{ ref('visit_occurrence') }} as visits on visits.visit_occurrence_id = ids.visit_occurrence_id
left join {{ ref('visit_id_map') }} as parents
    on parents.encounter_key = ids.parent_encounter_key and parents.depth > 0
left join {{ ref('omop_encounter_kinds') }} as kinds
    on kinds.identifier_kind = regexp_replace(encounters.identifier_system, '^.*/', '')
left join {{ ref('omop_visit_concepts') }} as concepts on concepts.class_code = encounters.class_code
left join {{ ref('provider_id_map') }} as providers using (practitioner_key)
left join {{ ref('care_site_id_map') }} as care_sites
    on care_sites.source = encounters.source and care_sites.organization_key = encounters.organization_key
where ids.depth > 0 and encounters.start_at is not null
