-- FR-AN4: emergency visits (visit concept 9203, or 262 for an admission through the ED) by
-- day and hour of arrival, per care site. Times are UTC, shifted with each person's dates.
select
    v.care_site_id,
    v.visit_start_datetime::date as visit_date,
    extract(hour from v.visit_start_datetime)::integer as arrival_hour,
    count(*)::integer as visits,
    count(*) filter (where v.visit_concept_id = 262)::integer as admitted
from {{ ref('visit_occurrence') }} as v
where v.visit_concept_id in (9203, 262)
group by v.care_site_id, visit_date, arrival_hour
