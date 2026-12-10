-- FR-CDM4: every routed clinical event is a row of exactly one OMOP table.
with landed as (
    select count(*) as n from {{ ref('condition_occurrence') }}
    union all select count(*) from {{ ref('procedure_occurrence') }}
    union all select count(*) from {{ ref('drug_exposure') }}
    union all select count(*) from {{ ref('measurement') }}
    union all select count(*) from {{ ref('observation') }}
)

select (select count(*) from {{ ref('clinical_events') }}) as routed, sum(n) as landed
from landed
having sum(n) <> (select count(*) from {{ ref('clinical_events') }})
