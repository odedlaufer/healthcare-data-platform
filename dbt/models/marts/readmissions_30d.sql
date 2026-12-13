-- FR-AN1: every inpatient stay (visit concept 9201, or 262 through the ED) as an index stay,
-- and whether the person was admitted again within 30 days of its discharge (ADR-013).
-- - A next stay starting before the discharge is a transfer or overlap, not a readmission.
-- - Unplanned: the readmission came through the ED (262), or followed an ED visit (9203) in
--   the day before it.
-- - followed_30d: the person is observed for 30 days after the discharge, so the stay can
--   count in a rate; a stay near the end of the data cannot.
with stays as (
    select
        visit_occurrence_id,
        person_id,
        care_site_id,
        visit_concept_id,
        visit_start_datetime,
        visit_end_datetime
    from {{ ref('visit_occurrence') }}
    where visit_concept_id in (9201, 262)
),

ordered as (
    select
        stays.*,
        lead(visit_occurrence_id) over by_person as next_visit_id,
        lead(visit_start_datetime) over by_person as next_start,
        lead(visit_concept_id) over by_person as next_concept_id
    from stays
    window by_person as (partition by person_id order by visit_start_datetime, visit_occurrence_id)
),

flagged as (
    select
        ordered.*,
        next_start > visit_end_datetime
        and next_start <= visit_end_datetime + interval '30 days' as readmitted
    from ordered
)

select
    f.visit_occurrence_id as index_visit_id,
    f.person_id,
    f.care_site_id,
    f.visit_start_datetime::date as admitted_on,
    f.visit_end_datetime::date as discharged_on,
    date_trunc('month', f.visit_end_datetime)::date as discharge_month,
    coalesce(p.observation_period_end_date >= (f.visit_end_datetime + interval '30 days')::date, false)
        as followed_30d,
    coalesce(f.readmitted, false) as readmitted_30d,
    case when f.readmitted then f.next_visit_id end as readmission_visit_id,
    case when f.readmitted then (f.next_start::date - f.visit_end_datetime::date) end
        as days_to_readmission,
    coalesce(
        f.readmitted and (
            f.next_concept_id = 262
            or exists (
                select 1
                from {{ ref('visit_occurrence') }} as ed
                where ed.person_id = f.person_id
                    and ed.visit_concept_id = 9203
                    and ed.visit_start_datetime >= f.next_start - interval '1 day'
                    and ed.visit_start_datetime <= f.next_start
            )
        ),
        false
    ) as unplanned
from flagged as f
left join {{ ref('observation_period') }} as p
    on p.person_id = f.person_id
    and f.visit_end_datetime::date between p.observation_period_start_date and p.observation_period_end_date
