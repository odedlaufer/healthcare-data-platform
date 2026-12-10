-- MIMIC's local codes (item ids, test, organism and antibiotic ids, drug names) to standard
-- concepts, from OHDSI's own MIMIC-IV conversion (seeds/ohdsi_mimic, vendored unchanged).
-- Each file covers one of MIMIC's FHIR code systems; every row there is a 'Maps to'.
{%- set files = [
    ('mimic-chartevents-d-items', 'gcpt_meas_chartevents_main_mod'),
    ('mimic-d-labitems', 'gcpt_meas_lab_loinc_mod'),
    ('mimic-d-items', 'gcpt_proc_itemid'),
    ('mimic-d-items', 'gcpt_proc_datetimeevents'),
    ('mimic-d-items', 'gcpt_outputevents'),
    ('mimic-microbiology-test', 'gcpt_micro_microtest'),
    ('mimic-microbiology-organism', 'gcpt_micro_organism'),
    ('mimic-microbiology-antibiotic', 'gcpt_micro_antibiotic'),
    ('mimic-medication-name', 'gcpt_drug_ndc'),
] %}
{%- for system, seed in files %}
select distinct
    '{{ system }}' as system_suffix,
    trim(concept_code) as concept_code,
    target_concept_id,
    '{{ seed }}' as mapping_file
from {{ ref(seed) }}
where target_concept_id is not null
{%- if not loop.last %}
union all
{%- endif %}
{%- endfor %}
