-- FR-AN4, FR-AN5: emergency visits by source, month and hour of arrival, for researchers
-- (daily counts are mostly under 11); counts under 11 suppressed.
select
    coalesce(c.care_site_source_value, 'unknown') as source,
    date_trunc('month', e.visit_date)::date as visit_month,
    e.arrival_hour,
    {{ suppress('sum(e.visits)') }} as visits,
    {{ suppress('sum(e.admitted)') }} as admitted
from {{ ref('ed_trends') }} as e
left join {{ ref('care_site') }} as c using (care_site_id)
group by source, visit_month, e.arrival_hour
