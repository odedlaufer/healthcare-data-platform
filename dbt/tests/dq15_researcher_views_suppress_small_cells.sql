-- DQ-15, FR-AN5: no researcher view shows a count from 1 to 10.
{{ config(tags=['dq15']) }}
{% set views = {
    'researcher_readmissions_by_month': ['index_stays', 'readmissions', 'unplanned_readmissions'],
    'researcher_length_of_stay': ['stays'],
    'researcher_diabetes_hba1c': ['cohort', 'tested', 'in_control'],
    'researcher_ed_visits_by_month': ['visits', 'admitted'],
} %}
{% for view, columns in views.items() %}
{% for column in columns %}
select '{{ view }}' as view_name, '{{ column }}' as column_name, {{ column }}::bigint as value
from {{ ref(view) }}
where {{ column }} between 1 and {{ var('small_cell_below') - 1 }}
{% if not loop.last %}union all{% endif %}
{% endfor %}
{% if not loop.last %}union all{% endif %}
{% endfor %}
