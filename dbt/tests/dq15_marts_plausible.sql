-- DQ-15: the marts' headline figures are within plausible ranges: a 30-day readmission rate
-- from 0 to 40% of followed index stays, and a mean inpatient stay from 0.5 to 30 days.
{{ config(tags=['dq15']) }}
with readmissions as (
    select
        count(*) filter (where followed_30d) as index_stays,
        count(*) filter (where followed_30d and readmitted_30d) as readmissions
    from {{ ref('readmissions_30d') }}
),

stays as (
    select sum(stays * los_days_mean) / nullif(sum(stays), 0) as mean_days
    from {{ ref('length_of_stay') }}
    where unit = 'inpatient'
)

select 'readmission rate' as figure, readmissions::numeric / nullif(index_stays, 0) as value
from readmissions
where index_stays > 0 and readmissions::numeric / index_stays > 0.40
union all
select 'mean inpatient length of stay (days)', mean_days
from stays
where mean_days is not null and (mean_days < 0.5 or mean_days > 30)
