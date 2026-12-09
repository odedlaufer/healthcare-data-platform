-- cdm.person (FR-CDM2): one row per golden person with a known year of birth.
-- People over 89 have no birth date in deid (Safe Harbor): their year of birth is 90 years
-- before their death, or before this run for the living, and month and day are left out.
with persons as (
    select p.*, m.person_id
    from {{ source('deid', 'person') }} as p
    inner join {{ ref('person_id_map') }} as m using (person_key)
    where p.birth_date is not null or p.aged_90_plus
),

concepts as (
    select * from {{ ref('omop_demographic_concepts') }}
)

select
    persons.person_id,
    coalesce(gender.concept_id, 0) as gender_concept_id,
    case
        when persons.aged_90_plus
            then extract(year from coalesce(persons.deceased_at, '{{ run_started_at }}'::timestamptz))::integer - 90
        else extract(year from persons.birth_date)::integer
    end as year_of_birth,
    case when not persons.aged_90_plus then extract(month from persons.birth_date)::integer end
        as month_of_birth,
    case when not persons.aged_90_plus then extract(day from persons.birth_date)::integer end
        as day_of_birth,
    case when not persons.aged_90_plus then persons.birth_date::timestamp end as birth_datetime,
    coalesce(race.concept_id, 0) as race_concept_id,
    coalesce(ethnicity.concept_id, 0) as ethnicity_concept_id,
    locations.location_id,
    null::integer as provider_id,
    null::integer as care_site_id,
    left(persons.person_key, 32)::varchar(50) as person_source_value,
    persons.gender::varchar(50) as gender_source_value,
    0 as gender_source_concept_id,
    persons.race_code::varchar(50) as race_source_value,
    0 as race_source_concept_id,
    persons.ethnicity_code::varchar(50) as ethnicity_source_value,
    0 as ethnicity_source_concept_id
from persons
left join concepts as gender on gender.kind = 'gender' and gender.source_code = persons.gender
left join concepts as race on race.kind = 'race' and race.source_code = persons.race_code
left join concepts as ethnicity
    on ethnicity.kind = 'ethnicity' and ethnicity.source_code = persons.ethnicity_code
left join {{ ref('location') }} as locations
    on locations.state is not distinct from persons.state::varchar(2)
    and locations.zip is not distinct from persons.zip3::varchar(9)
