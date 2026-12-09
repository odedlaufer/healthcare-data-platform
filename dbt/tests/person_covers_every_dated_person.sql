-- Every de-identified person with a birth date (or over 89) is in cdm.person exactly once.
select p.person_key
from {{ source('deid', 'person') }} as p
left join {{ ref('person_id_map') }} as m using (person_key)
left join {{ ref('person') }} as c on c.person_id = m.person_id
where (p.birth_date is not null or p.aged_90_plus)
group by p.person_key
having count(c.person_id) <> 1
