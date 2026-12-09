-- cdm.care_site (FR-CDM2): one per source organisation. The source (hospital_a, mimic) is
-- the care site's source value, which row-level security by care site uses (GOV-2).
select
    care_site_id,
    null::varchar(255) as care_site_name,
    0 as place_of_service_concept_id,
    null::integer as location_id,
    source::varchar(50) as care_site_source_value,
    null::varchar(50) as place_of_service_source_value
from {{ ref('care_site_id_map') }}
