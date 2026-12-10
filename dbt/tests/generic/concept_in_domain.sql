{#- DQ-10: every concept id is 0 (unmapped) or a standard concept of the domain, or of one of
    the domains when a list is given. -#}
{% test concept_in_domain(model, column_name, domain) %}
{%- set domains = [domain] if domain is string else domain -%}
select m.{{ column_name }}
from {{ model }} as m
where m.{{ column_name }} <> 0
  and not exists (
      select 1
      from {{ source('vocab', 'concept') }} as c
      where c.concept_id = m.{{ column_name }}
        and c.domain_id in ({% for d in domains %}'{{ d }}'{% if not loop.last %}, {% endif %}{% endfor %})
        and c.standard_concept = 'S'
  )
{% endtest %}
