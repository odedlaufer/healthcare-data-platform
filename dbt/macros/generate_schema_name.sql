{#- Models go to the schema they name (cdm, omop_stage), not dbt's <target>_<schema>. The
    vocab_refresh DAG's test build adds var schema_suffix (_next), so it builds beside the
    live CDM, never over it (FR-AF3). -#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {{ (custom_schema_name or target.schema) | trim }}{{ var('schema_suffix', '') }}
{%- endmacro %}
