{#
  OMOP eras (FR-CDM2): a person's intervals of one concept, joined when the next interval starts
  within `persistence_days` of the latest end so far (OHDSI's 30-day persistence window).
  `intervals` is a query with person_id, concept_id, start_date and end_date.
  Gives person_id, concept_id, era_start_date, era_end_date, interval_count and gap_days, the
  days inside the era that no interval covers.
#}
{% macro eras(intervals, persistence_days=30) %}
with intervals as (
    {{ intervals }}
),

ordered as (
    select
        person_id,
        concept_id,
        start_date,
        greatest(end_date, start_date) as end_date,
        max(greatest(end_date, start_date)) over (
            partition by person_id, concept_id
            order by start_date, end_date
            rows between unbounded preceding and 1 preceding
        ) as previous_end
    from intervals
),

numbered as (
    select
        *,
        sum(case when previous_end is null or start_date > previous_end + {{ persistence_days }} then 1 else 0 end)
            over (partition by person_id, concept_id order by start_date, end_date rows unbounded preceding)
            as era_number,
        case
            when previous_end is null or start_date > previous_end + {{ persistence_days }} then 0
            else greatest(start_date - previous_end - 1, 0)
        end as gap
    from ordered
)

select
    person_id,
    concept_id,
    min(start_date) as era_start_date,
    max(end_date) as era_end_date,
    count(*)::integer as interval_count,
    sum(gap)::integer as gap_days
from numbered
group by person_id, concept_id, era_number
{% endmacro %}
