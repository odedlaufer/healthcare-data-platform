-- FR-AN4, FR-AN5: emergency visits by month and hour of arrival, for researchers (daily
-- counts are mostly under 11); counts under 11 suppressed.
select
    care_site_id,
    date_trunc('month', visit_date)::date as visit_month,
    arrival_hour,
    {{ suppress('sum(visits)') }} as visits,
    {{ suppress('sum(admitted)') }} as admitted
from {{ ref('ed_trends') }}
group by care_site_id, visit_month, arrival_hour
