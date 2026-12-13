-- FR-AN3, FR-AN5: HbA1c control in the diabetes cohort by care site, for researchers; counts
-- under 11 suppressed, and the share in control with them.
with counts as (
    select
        care_site_id,
        count(*) as cohort,
        count(*) filter (where in_control is not null) as tested,
        count(*) filter (where in_control) as in_control
    from {{ ref('diabetes_hba1c') }}
    group by care_site_id
)

select
    care_site_id,
    {{ suppress('cohort') }} as cohort,
    {{ suppress('tested') }} as tested,
    {{ suppress('in_control') }} as in_control,
    {{ suppressed_rate('in_control', 'tested') }} as share_in_control
from counts
