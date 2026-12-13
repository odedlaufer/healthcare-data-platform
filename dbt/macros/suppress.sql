{#- FR-AN5: a count of 1 to 10 is suppressed (NULL) in researcher views; 0 and 11+ are shown. -#}
{% macro suppress(count) -%}
    case when {{ count }} between 1 and {{ var('small_cell_below') - 1 }} then null else {{ count }} end
{%- endmacro %}

{#- A rate shown only when both of its counts are. -#}
{% macro suppressed_rate(numerator, denominator) -%}
    case
        when {{ numerator }} between 1 and {{ var('small_cell_below') - 1 }}
            or {{ denominator }} between 1 and {{ var('small_cell_below') - 1 }}
            then null
        else round({{ numerator }}::numeric / nullif({{ denominator }}, 0), 4)
    end
{%- endmacro %}
