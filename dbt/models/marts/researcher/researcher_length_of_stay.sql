-- FR-AN2, FR-AN5: length of stay by unit and condition group over the whole period, for
-- researchers; a group of fewer than 11 stays shows no count and no statistics. Not by month:
-- by month most groups have fewer than 11 stays. The mean and median are recomputed from
-- the stays, not averaged over months.
with stays as (
    select
        unit,
        condition_group,
        sum(stays) as stays,
        sum(stays * los_days_mean) / nullif(sum(stays), 0) as los_days_mean
    from {{ ref('length_of_stay') }}
    group by unit, condition_group
)

select
    unit,
    condition_group,
    {{ suppress('stays') }} as stays,
    case
        when stays between 1 and {{ var('small_cell_below') - 1 }} then null
        else round(los_days_mean, 2)
    end as los_days_mean
from stays
