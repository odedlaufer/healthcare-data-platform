-- Eras (FR-CDM2): each era ends on or after it starts, has at least one record, and no two
-- eras of one person and concept overlap or lie within the 30-day persistence window.
with eras as (
    select person_id, drug_concept_id as concept_id, drug_era_start_date as start_date,
        drug_era_end_date as end_date, drug_exposure_count as records, 'drug' as kind
    from {{ ref('drug_era') }}
    union all
    select person_id, condition_concept_id, condition_era_start_date, condition_era_end_date,
        condition_occurrence_count, 'condition'
    from {{ ref('condition_era') }}
),

checked as (
    select
        *,
        lag(end_date) over (partition by kind, person_id, concept_id order by start_date) as previous_end
    from eras
)

select kind, person_id, concept_id, start_date, end_date
from checked
where end_date < start_date
    or records < 1
    or start_date <= previous_end + 30
