-- FR-AN3: the diabetes cohort (condition group "diabetes": SNOMED 201820 and descendants,
-- ADR-013) with each person's last HbA1c (LOINC 4548-4 and 17856-6, in %) and whether it is
-- in control: below var hba1c_control_below (7.0 %, the usual adult target). A person with
-- no HbA1c test has none, and is not counted as in or out of control.
with cohort as (
    select person_id, min(condition_start_date) as diagnosed_on
    from {{ ref('condition_group_events') }}
    where condition_group = 'diabetes'
    group by person_id
),

tests as (
    select distinct on (m.person_id)
        m.person_id,
        m.measurement_date,
        m.value_as_number
    from {{ ref('measurement') }} as m
    inner join cohort using (person_id)
    where m.measurement_concept_id in (3004410, 3005673)
        and m.value_as_number is not null
        and (m.unit_concept_id = 8554 or m.unit_source_value = '%')
    order by m.person_id, m.measurement_datetime desc, m.measurement_id desc
)

select
    c.person_id,
    p.care_site_id,
    c.diagnosed_on,
    t.measurement_date as last_hba1c_on,
    t.value_as_number as last_hba1c_percent,
    case
        when t.value_as_number is null then null
        else t.value_as_number < {{ var('hba1c_control_below') }}
    end as in_control
from cohort as c
inner join {{ ref('person') }} as p using (person_id)
left join tests as t using (person_id)
