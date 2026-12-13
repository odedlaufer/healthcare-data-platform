-- FR-AN1, FR-AN5: 30-day readmissions by month of discharge and source (provider), for
-- researchers: index stays followed 30 days only; any count under 11 is suppressed, and so is
-- a rate built from one. By source rather than care site, so fewer cells are too small.
with counts as (
    select
        r.discharge_month,
        coalesce(c.care_site_source_value, 'unknown') as source,
        count(*) filter (where r.followed_30d) as index_stays,
        count(*) filter (where r.followed_30d and r.readmitted_30d) as readmissions,
        count(*) filter (where r.followed_30d and r.unplanned) as unplanned
    from {{ ref('readmissions_30d') }} as r
    left join {{ ref('care_site') }} as c using (care_site_id)
    group by r.discharge_month, source
)

select
    discharge_month,
    source,
    {{ suppress('index_stays') }} as index_stays,
    {{ suppress('readmissions') }} as readmissions,
    {{ suppress('unplanned') }} as unplanned_readmissions,
    {{ suppressed_rate('readmissions', 'index_stays') }} as readmission_rate
from counts
