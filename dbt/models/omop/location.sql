-- cdm.location (FR-CDM2): the generalised places people live in (FR-DE3), state and 3-digit
-- ZIP only. Street, city and full ZIP never reach deid.
with places as (
    select distinct state, zip3
    from {{ source('deid', 'person') }}
    where state is not null or zip3 is not null
)

select
    row_number() over (order by state, zip3)::integer as location_id,
    null::varchar(50) as address_1,
    null::varchar(50) as address_2,
    null::varchar(50) as city,
    state::varchar(2) as state,
    zip3::varchar(9) as zip,
    null::varchar(20) as county,
    concat_ws('-', state, zip3)::varchar(50) as location_source_value,
    null::integer as country_concept_id,
    null::varchar(80) as country_source_value,
    null::numeric as latitude,
    null::numeric as longitude
from places
