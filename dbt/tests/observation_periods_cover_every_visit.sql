-- FR-CDM6: every visit falls inside its person's observation period.
select v.visit_occurrence_id
from {{ ref('visit_occurrence') }} as v
left join {{ ref('observation_period') }} as o
    on o.person_id = v.person_id
    and v.visit_start_date >= o.observation_period_start_date
    and v.visit_end_date <= o.observation_period_end_date
where o.observation_period_id is null
