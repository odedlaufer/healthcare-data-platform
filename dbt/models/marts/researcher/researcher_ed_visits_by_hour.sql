-- FR-AN4, FR-AN5: emergency visits by source and hour of arrival over the whole period, for
-- researchers; counts under 11 suppressed. Not by month: by month and hour almost every count
-- is under 11.
select
    coalesce(c.care_site_source_value, 'unknown') as source,
    e.arrival_hour,
    {{ suppress('sum(e.visits)') }} as visits,
    {{ suppress('sum(e.admitted)') }} as admitted
from {{ ref('ed_trends') }} as e
left join {{ ref('care_site') }} as c using (care_site_id)
group by source, e.arrival_hour
