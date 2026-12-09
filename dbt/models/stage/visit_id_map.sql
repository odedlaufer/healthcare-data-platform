-- OMOP's visit_occurrence_id is an integer; the encounter's record key is a 63-bit HMAC.
-- Numbered in key order, like person_id_map.
select
    encounter_key,
    row_number() over (order by encounter_key)::integer as visit_occurrence_id
from {{ source('deid', 'encounter') }}
