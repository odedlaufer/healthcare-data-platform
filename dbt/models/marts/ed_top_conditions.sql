-- FR-AN4: the conditions recorded at emergency visits, most frequent first: the standard
-- concept's name where mapped, else the condition group, else the source code (ADR-013).
with ed_conditions as (
    select
        v.care_site_id,
        coalesce(
            nullif(concept.concept_name, 'No matching concept'),
            groups.condition_group,
            c.condition_source_value
        ) as condition,
        c.visit_occurrence_id
    from {{ ref('condition_occurrence') }} as c
    inner join {{ ref('visit_occurrence') }} as v using (visit_occurrence_id)
    left join {{ source('vocab', 'concept') }} as concept
        on concept.concept_id = c.condition_concept_id and c.condition_concept_id <> 0
    left join {{ ref('condition_group_events') }} as groups using (condition_occurrence_id)
    where v.visit_concept_id in (9203, 262)
)

select
    care_site_id,
    condition,
    count(distinct visit_occurrence_id)::integer as visits,
    rank() over (partition by care_site_id order by count(distinct visit_occurrence_id) desc)::integer
        as rank
from ed_conditions
group by care_site_id, condition
