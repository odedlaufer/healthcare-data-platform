-- cdm.observation_period (FR-CDM6): each person's span from the first to the last day of
-- their visits and clinical events. People with neither (Clinic B only, ADR-008) have none.
with days as (
    select person_id, visit_start_date as first_day, visit_end_date as last_day
    from {{ ref('visit_occurrence') }}
    union all
    select person_id, start_date, coalesce(end_date, start_date)
    from {{ ref('clinical_events') }}
)

select
    person_id as observation_period_id,
    person_id,
    min(first_day) as observation_period_start_date,
    max(greatest(first_day, last_day)) as observation_period_end_date,
    32817 as period_type_concept_id
from days
group by person_id
