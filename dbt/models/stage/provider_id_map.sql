-- OMOP's provider_id is an integer; a practitioner's record key is a 63-bit HMAC. One per
-- practitioner on a de-identified encounter, numbered in key order.
select
    practitioner_key,
    row_number() over (order by practitioner_key)::integer as provider_id
from (
    select distinct practitioner_key
    from {{ source('deid', 'encounter') }}
    where practitioner_key is not null
) as practitioners
