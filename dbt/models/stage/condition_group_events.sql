-- Conditions in the marts' condition groups (seed condition_groups): a standard concept that
-- descends from the group's SNOMED concept, or, while the vocabularies have no SNOMED
-- (ADR-013), an unmapped condition whose source code is one of the group's SNOMED codes.
-- Synthea codes conditions in SNOMED, so Hospital A's records are grouped by their code until
-- SNOMED is loaded; then the concepts take over with no change here.
with groups as (
    select distinct condition_group, priority, ancestor_concept_id
    from {{ ref('condition_groups') }}
),

by_concept as (
    select c.condition_occurrence_id, g.condition_group, g.priority
    from {{ ref('condition_occurrence') }} as c
    inner join {{ source('vocab', 'concept_ancestor') }} as a
        on a.descendant_concept_id = c.condition_concept_id
    inner join groups as g on g.ancestor_concept_id = a.ancestor_concept_id
    where c.condition_concept_id <> 0
),

by_source_code as (
    select c.condition_occurrence_id, g.condition_group, g.priority
    from {{ ref('condition_occurrence') }} as c
    inner join {{ ref('condition_groups') }} as g on g.snomed_code = c.condition_source_value
    where c.condition_concept_id = 0
),

grouped as (
    select * from by_concept
    union
    select * from by_source_code
)

select
    c.condition_occurrence_id,
    c.person_id,
    c.visit_occurrence_id,
    c.condition_start_date,
    g.condition_group,
    g.priority
from grouped as g
inner join {{ ref('condition_occurrence') }} as c using (condition_occurrence_id)
