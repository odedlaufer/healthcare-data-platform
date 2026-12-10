-- OMOP's visit ids are integers; the encounter's record key is a 63-bit HMAC. A top-level
-- encounter is a visit (visit_occurrence). One that is part of another (FHIR Encounter.partOf:
-- MIMIC's ED and ICU stays within a hospital admission) is a visit detail under its top-level
-- encounter's visit, with its parent detail when it is nested deeper (ADR-011). An encounter
-- whose partOf is not in the deid zone counts as top level. Numbered in key order, like
-- person_id_map.
with recursive tree as (
    select
        encounters.encounter_key,
        encounters.encounter_key as visit_encounter_key,
        null::bigint as parent_encounter_key,
        0 as depth
    from {{ source('deid', 'encounter') }} as encounters
    where encounters.part_of_key is null
        or not exists (
            select 1
            from {{ source('deid', 'encounter') }} as parents
            where parents.encounter_key = encounters.part_of_key
        )
    union all
    select
        children.encounter_key,
        tree.visit_encounter_key,
        children.part_of_key,
        tree.depth + 1
    from {{ source('deid', 'encounter') }} as children
    inner join tree on children.part_of_key = tree.encounter_key
    where tree.depth < 10
),

visits as (
    select
        encounter_key as visit_encounter_key,
        row_number() over (order by encounter_key)::integer as visit_occurrence_id
    from tree
    where depth = 0
),

details as (
    select
        encounter_key,
        row_number() over (order by encounter_key)::integer as visit_detail_id
    from tree
    where depth > 0
)

select
    tree.encounter_key,
    tree.visit_encounter_key,
    tree.parent_encounter_key,
    tree.depth,
    visits.visit_occurrence_id,
    details.visit_detail_id
from tree
inner join visits using (visit_encounter_key)
left join details using (encounter_key)
