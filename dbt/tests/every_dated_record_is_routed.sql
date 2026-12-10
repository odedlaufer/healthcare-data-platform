-- FR-CDM4: every dated clinical record of a person in cdm.person is routed at least once.
with dated as (
    select condition_key as record_key, person_key from {{ source('deid', 'condition') }}
    where coalesce(onset_at, recorded_at) is not null
    union all
    select procedure_key, person_key from {{ source('deid', 'procedure') }} where performed_start is not null
    union all
    select observation_key, person_key from {{ source('deid', 'observation') }} where effective_at is not null
    union all
    select medication_request_key, person_key from {{ source('deid', 'medication_request') }}
    where authored_at is not null
    union all
    select immunization_key, person_key from {{ source('deid', 'immunization') }} where occurrence_at is not null
)

select dated.record_key
from dated
inner join {{ ref('person_id_map') }} as persons using (person_key)
inner join {{ ref('person') }} as cdm_persons on cdm_persons.person_id = persons.person_id
where not exists (select 1 from {{ ref('clinical_events') }} as e where e.record_key = dated.record_key)
