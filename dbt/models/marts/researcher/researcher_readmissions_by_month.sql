-- FR-AN1, FR-AN5: 30-day readmissions by month of discharge and care site, for researchers:
-- index stays followed 30 days only; any count under 11 is suppressed, and so is a rate built
-- from one.
with counts as (
    select
        discharge_month,
        care_site_id,
        count(*) filter (where followed_30d) as index_stays,
        count(*) filter (where followed_30d and readmitted_30d) as readmissions,
        count(*) filter (where followed_30d and unplanned) as unplanned
    from {{ ref('readmissions_30d') }}
    group by discharge_month, care_site_id
)

select
    discharge_month,
    care_site_id,
    {{ suppress('index_stays') }} as index_stays,
    {{ suppress('readmissions') }} as readmissions,
    {{ suppress('unplanned') }} as unplanned_readmissions,
    {{ suppressed_rate('readmissions', 'index_stays') }} as readmission_rate
from counts
