-- cdm.drug_exposure (FR-CDM2): prescriptions and immunizations, and any record whose standard
-- concept is a drug. With no duration in the source, an exposure ends the day it starts.
select
    row_number() over (order by source_table, record_key, concept_id)::integer as drug_exposure_id,
    person_id,
    concept_id as drug_concept_id,
    start_date as drug_exposure_start_date,
    start_datetime as drug_exposure_start_datetime,
    coalesce(end_date, start_date) as drug_exposure_end_date,
    coalesce(end_datetime, start_datetime) as drug_exposure_end_datetime,
    null::date as verbatim_end_date,
    32817 as drug_type_concept_id,
    null::varchar(20) as stop_reason,
    null::integer as refills,
    null::numeric as quantity,
    null::integer as days_supply,
    null::text as sig,
    0 as route_concept_id,
    null::varchar(50) as lot_number,
    null::integer as provider_id,
    visit_occurrence_id,
    null::integer as visit_detail_id,
    left(code, 50)::varchar(50) as drug_source_value,
    source_concept_id as drug_source_concept_id,
    null::varchar(50) as route_source_value,
    null::varchar(50) as dose_unit_source_value
from {{ ref('clinical_events') }}
where cdm_table = 'drug_exposure'
