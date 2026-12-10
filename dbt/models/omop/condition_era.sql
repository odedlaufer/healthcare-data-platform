-- cdm.condition_era (FR-CDM2): condition occurrences of one standard concept, joined across
-- gaps of up to 30 days (OHDSI's standard condition era). Unmapped conditions (concept 0) have
-- no era; with no SNOMED in the loaded vocabularies the table is empty until it is loaded.
{% set occurrences %}
    select
        person_id,
        condition_concept_id as concept_id,
        condition_start_date as start_date,
        coalesce(condition_end_date, condition_start_date) as end_date
    from {{ ref('condition_occurrence') }}
    where condition_concept_id <> 0
{% endset %}

select
    row_number() over (order by person_id, concept_id, era_start_date)::integer as condition_era_id,
    person_id,
    concept_id as condition_concept_id,
    era_start_date as condition_era_start_date,
    era_end_date as condition_era_end_date,
    interval_count as condition_occurrence_count
from ({{ eras(occurrences) }}) as eras
