-- FR-AN1, FR-AN5: 30-day readmissions by year of discharge and source (provider), for
-- researchers: index stays followed 30 days only; any count under 11 is suppressed, and so is
-- a rate built from one. By year, not month: by month most readmission counts are 1 to 10, and
-- suppressing them left only the months with none, which read as a rate of 0.
with counts as (
    select
        extract(year from r.discharged_on)::integer as discharge_year,
        coalesce(c.care_site_source_value, 'unknown') as source,
        count(*) filter (where r.followed_30d) as index_stays,
        count(*) filter (where r.followed_30d and r.readmitted_30d) as readmissions,
        count(*) filter (where r.followed_30d and r.unplanned) as unplanned
    from {{ ref('readmissions_30d') }} as r
    left join {{ ref('care_site') }} as c using (care_site_id)
    group by discharge_year, source
)

select
    discharge_year,
    source,
    {{ suppress('index_stays') }} as index_stays,
    {{ suppress('readmissions') }} as readmissions,
    {{ suppress('unplanned') }} as unplanned_readmissions,
    {{ suppressed_rate('readmissions', 'index_stays') }} as readmission_rate
from counts
