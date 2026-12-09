-- OMOP's person_id is an integer (CDM 5.4); the pseudonym (person_key) is 64 hex digits.
-- Numbered in pseudonym order: the same persons always get the same ids, and the ids reveal
-- nothing that the pseudonym does not.
select
    person_key,
    row_number() over (order by person_key)::integer as person_id
from {{ source('deid', 'person') }}
