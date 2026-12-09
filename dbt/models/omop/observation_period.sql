-- cdm.observation_period (FR-CDM6): each person's span from the first to the last day of
-- their visits. Widened to every clinical event as those tables are added. People with no
-- visits (Clinic B only, ADR-008) have no observation period.
select
    person_id as observation_period_id,
    person_id,
    min(visit_start_date) as observation_period_start_date,
    max(visit_end_date) as observation_period_end_date,
    32817 as period_type_concept_id
from {{ ref('visit_occurrence') }}
group by person_id
