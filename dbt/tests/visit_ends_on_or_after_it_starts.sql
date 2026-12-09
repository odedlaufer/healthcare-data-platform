-- OMOP: a visit cannot end before it starts (deid keeps every interval, DQ-09).
select visit_occurrence_id
from {{ ref('visit_occurrence') }}
where visit_end_date < visit_start_date or visit_end_datetime < visit_start_datetime
