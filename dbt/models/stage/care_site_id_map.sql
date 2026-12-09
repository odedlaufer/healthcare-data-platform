-- One care site per source organisation (Hospital A's Synthea organisations, MIMIC's
-- hospital), so each provider can be told apart in the CDM (GOV-2).
select
    source,
    organization_key,
    row_number() over (order by source, organization_key)::integer as care_site_id
from (
    select distinct source, organization_key
    from {{ source('deid', 'encounter') }}
    where organization_key is not null
) as organisations
