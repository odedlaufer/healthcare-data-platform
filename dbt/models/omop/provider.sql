-- cdm.provider (FR-CDM2): each de-identified practitioner on an encounter (Hospital A; MIMIC's
-- encounters name none). A practitioner is known only by a pseudonymous record key: no name,
-- NPI, DEA number or demographics reach the deid zone. The care site is the organisation of
-- most of their encounters.
with sites as (
    select
        encounters.practitioner_key,
        care_sites.care_site_id,
        row_number() over (
            partition by encounters.practitioner_key
            order by count(*) desc, care_sites.care_site_id
        ) as rank
    from {{ source('deid', 'encounter') }} as encounters
    inner join {{ ref('care_site_id_map') }} as care_sites
        on care_sites.source = encounters.source
        and care_sites.organization_key = encounters.organization_key
    where encounters.practitioner_key is not null
    group by encounters.practitioner_key, care_sites.care_site_id
)

select
    providers.provider_id,
    null::varchar(255) as provider_name,
    null::varchar(20) as npi,
    null::varchar(20) as dea,
    null::integer as specialty_concept_id,
    sites.care_site_id,
    null::integer as year_of_birth,
    null::integer as gender_concept_id,
    providers.practitioner_key::varchar(50) as provider_source_value,
    null::varchar(50) as specialty_source_value,
    null::integer as specialty_source_concept_id,
    null::varchar(50) as gender_source_value,
    null::integer as gender_source_concept_id
from {{ ref('provider_id_map') }} as providers
left join sites on sites.practitioner_key = providers.practitioner_key and sites.rank = 1
