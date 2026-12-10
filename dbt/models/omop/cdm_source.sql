-- cdm.cdm_source (FR-CDM2): the one row describing this CDM, which DQD and Achilles read.
-- The vocabulary version is the loaded Athena release's; the CDM version concept is looked up
-- in the vocabularies, 0 when the release lacks it.
select
    'Healthcare Data Platform: Hospital A (Synthea) and MIMIC-IV demo'::varchar(255) as cdm_source_name,
    'HDP'::varchar(25) as cdm_source_abbreviation,
    'Healthcare Data Platform'::varchar(255) as cdm_holder,
    'De-identified Synthea Hospital A and MIMIC-IV demo FHIR data, with Clinic B registry '
    'persons (ADR-008), built from the deid zone.'::text as source_description,
    'https://github.com/odedlaufer/healthcare-data-platform'::varchar(255)
        as source_documentation_reference,
    'https://github.com/odedlaufer/healthcare-data-platform/tree/main/dbt'::varchar(255)
        as cdm_etl_reference,
    '{{ run_started_at }}'::date as source_release_date,
    '{{ run_started_at }}'::date as cdm_release_date,
    'v5.4'::varchar(10) as cdm_version,
    coalesce(
        (
            select min(concept_id)
            from {{ source('vocab', 'concept') }}
            where vocabulary_id = 'CDM' and concept_name = 'OMOP CDM Version 5.4'
        ),
        0
    ) as cdm_version_concept_id,
    (
        select vocabulary_version
        from {{ source('vocab', 'vocabulary') }}
        where vocabulary_id = 'None'
    )::varchar(20) as vocabulary_version
