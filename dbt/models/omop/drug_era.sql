-- cdm.drug_era (FR-CDM2): drug exposures rolled up to their RxNorm or RxNorm Extension
-- ingredients, joined across gaps of up to 30 days (OHDSI's standard drug era). Exposures
-- without a standard drug concept have no ingredient and no era.
{% set exposures %}
    select
        exposures.person_id,
        ancestors.ancestor_concept_id as concept_id,
        exposures.drug_exposure_start_date as start_date,
        exposures.drug_exposure_end_date as end_date
    from {{ ref('drug_exposure') }} as exposures
    inner join {{ source('vocab', 'concept_ancestor') }} as ancestors
        on ancestors.descendant_concept_id = exposures.drug_concept_id
    inner join {{ source('vocab', 'concept') }} as ingredients
        on ingredients.concept_id = ancestors.ancestor_concept_id
        and ingredients.vocabulary_id in ('RxNorm', 'RxNorm Extension')
        and ingredients.concept_class_id = 'Ingredient'
        and ingredients.invalid_reason is null
    where exposures.drug_concept_id <> 0
{% endset %}

select
    row_number() over (order by person_id, concept_id, era_start_date)::integer as drug_era_id,
    person_id,
    concept_id as drug_concept_id,
    era_start_date as drug_era_start_date,
    era_end_date as drug_era_end_date,
    interval_count as drug_exposure_count,
    gap_days
from ({{ eras(exposures) }}) as eras
