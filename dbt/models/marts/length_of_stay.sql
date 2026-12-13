-- FR-AN2: length of stay by unit, condition group and month of discharge (ADR-013).
-- Units: inpatient stays (visit concept 9201, or 262 through the ED) and the ICU stays inside
-- them (visit_detail 32037, MIMIC). A stay's condition group is the first, by the seed's
-- priority, of the groups its conditions fall in; "other" when none.
with stays as (
    select
        v.visit_occurrence_id,
        'inpatient' as unit,
        v.visit_start_datetime as start_at,
        v.visit_end_datetime as end_at
    from {{ ref('visit_occurrence') }} as v
    where v.visit_concept_id in (9201, 262)
    union all
    select
        d.visit_occurrence_id,
        'icu' as unit,
        d.visit_detail_start_datetime,
        d.visit_detail_end_datetime
    from {{ ref('visit_detail') }} as d
    where d.visit_detail_concept_id = 32037
),

stay_groups as (
    select distinct on (visit_occurrence_id) visit_occurrence_id, condition_group
    from {{ ref('condition_group_events') }}
    where visit_occurrence_id is not null
    order by visit_occurrence_id, priority, condition_group
),

measured as (
    select
        date_trunc('month', s.end_at)::date as discharge_month,
        s.unit,
        coalesce(g.condition_group, 'other') as condition_group,
        extract(epoch from (s.end_at - s.start_at)) / 86400.0 as los_days
    from stays as s
    left join stay_groups as g using (visit_occurrence_id)
    where s.end_at >= s.start_at
)

select
    discharge_month,
    unit,
    condition_group,
    count(*)::integer as stays,
    round(avg(los_days)::numeric, 2) as los_days_mean,
    round((percentile_cont(0.5) within group (order by los_days))::numeric, 2) as los_days_median,
    round((percentile_cont(0.9) within group (order by los_days))::numeric, 2) as los_days_p90
from measured
group by discharge_month, unit, condition_group
