-- FR-CDM3: every distinct source code to its source concept and its standard concepts.
-- Athena codes go through 'Maps to' (a standard concept maps to itself); MIMIC's local codes
-- through OHDSI's MIMIC mapping (mimic_local_concepts). A code with several standard targets
-- gives several rows, and its record several CDM rows, as OMOP prescribes. A target that is
-- not a valid standard concept in the loaded vocabularies is dropped: no standard concept,
-- no row but the one with concept 0.
with codes as (
    select distinct 'condition' as source_table, code_system, code from {{ source('deid', 'condition') }}
    union
    select distinct 'procedure', code_system, code from {{ source('deid', 'procedure') }}
    union
    select distinct 'observation', code_system, code from {{ source('deid', 'observation') }}
    union
    select distinct 'medication_request', medication_system, medication_code
    from {{ source('deid', 'medication_request') }}
    union
    select distinct 'immunization', vaccine_system, vaccine_code from {{ source('deid', 'immunization') }}
),

with_vocabulary as (
    select
        codes.*,
        systems.vocabulary_id,
        coalesce(systems.licence_restricted, false) as licence_restricted,
        case
            when systems.dot_after is null or codes.code like '%.%' then codes.code
            -- ICD-9-CM external causes (E codes) keep four characters before the dot.
            when systems.vocabulary_id = 'ICD9CM' and codes.code like 'E%' and length(codes.code) > 4
                then left(codes.code, 4) || '.' || substr(codes.code, 5)
            when length(codes.code) > systems.dot_after
                then left(codes.code, systems.dot_after) || '.' || substr(codes.code, systems.dot_after + 1)
            else codes.code
        end as concept_code
    from codes
    left join {{ ref('fhir_code_systems') }} as systems on codes.code_system like systems.system_pattern
),

candidates as (
    select
        w.source_table, w.code_system, w.code, w.vocabulary_id, w.licence_restricted,
        coalesce(source_concepts.concept_id, 0) as source_concept_id,
        maps_to.concept_id_2 as target_concept_id
    from with_vocabulary as w
    left join {{ source('vocab', 'concept') }} as source_concepts
        on source_concepts.vocabulary_id = w.vocabulary_id
        and source_concepts.concept_code = w.concept_code
    left join {{ source('vocab', 'concept_relationship') }} as maps_to
        on maps_to.concept_id_1 = source_concepts.concept_id
        and maps_to.relationship_id = 'Maps to'
        and maps_to.invalid_reason is null
    union all
    select
        codes.source_table, codes.code_system, codes.code, 'OHDSI MIMIC mapping', false, 0,
        local_concepts.target_concept_id
    from codes
    inner join {{ ref('mimic_local_concepts') }} as local_concepts
        on codes.code_system like '%/' || local_concepts.system_suffix
        and local_concepts.concept_code = codes.code
),

resolved as (
    select candidates.*, standard_concepts.concept_id, standard_concepts.domain_id
    from candidates
    left join {{ source('vocab', 'concept') }} as standard_concepts
        on standard_concepts.concept_id = candidates.target_concept_id
        and standard_concepts.standard_concept = 'S'
        and standard_concepts.invalid_reason is null
),

mapped as (
    select distinct
        source_table, code_system, code, vocabulary_id, licence_restricted, source_concept_id,
        concept_id, domain_id
    from resolved
    where concept_id is not null
),

unmapped as (
    select distinct on (r.source_table, r.code_system, r.code)
        r.source_table, r.code_system, r.code, r.vocabulary_id, r.licence_restricted,
        r.source_concept_id, 0 as concept_id, null::text as domain_id
    from resolved as r
    where not exists (
        select 1 from mapped as m
        where m.source_table = r.source_table
            and m.code_system is not distinct from r.code_system
            and m.code is not distinct from r.code
    )
    order by r.source_table, r.code_system, r.code, r.vocabulary_id nulls last, r.source_concept_id desc
)

select * from mapped
union all
select * from unmapped
