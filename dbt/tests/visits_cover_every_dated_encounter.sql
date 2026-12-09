-- Every de-identified encounter with a start time, of a person in cdm.person, is a visit.
select e.encounter_key
from {{ source('deid', 'encounter') }} as e
inner join {{ ref('person_id_map') }} as p using (person_key)
inner join {{ ref('person') }} as c on c.person_id = p.person_id
left join {{ ref('visit_id_map') }} as m using (encounter_key)
left join {{ ref('visit_occurrence') }} as v on v.visit_occurrence_id = m.visit_occurrence_id
where e.start_at is not null and v.visit_occurrence_id is null
