-- cdm.death (FR-CDM2): every person in cdm.person with a (shifted) date of death.
select
    persons.person_id,
    (p.deceased_at at time zone 'UTC')::date as death_date,
    (p.deceased_at at time zone 'UTC') as death_datetime,
    32817 as death_type_concept_id,
    null::integer as cause_concept_id,
    null::varchar(50) as cause_source_value,
    null::integer as cause_source_concept_id
from {{ source('deid', 'person') }} as p
inner join {{ ref('person_id_map') }} as persons using (person_key)
inner join {{ ref('person') }} as cdm_persons on cdm_persons.person_id = persons.person_id
where p.deceased_at is not null
