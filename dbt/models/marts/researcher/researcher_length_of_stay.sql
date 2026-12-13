-- FR-AN2, FR-AN5: length of stay for researchers; a group of fewer than 11 stays shows no
-- count and no statistics.
select
    discharge_month,
    unit,
    condition_group,
    {{ suppress('stays') }} as stays,
    case when stays between 1 and {{ var('small_cell_below') - 1 }} then null else los_days_mean end
        as los_days_mean,
    case when stays between 1 and {{ var('small_cell_below') - 1 }} then null else los_days_median end
        as los_days_median
from {{ ref('length_of_stay') }}
