-- ADR-011: a visit detail belongs to its visit's person and lies within the visit, which spans
-- its details.
select d.visit_detail_id
from {{ ref('visit_detail') }} as d
inner join {{ ref('visit_occurrence') }} as v using (visit_occurrence_id)
where d.person_id <> v.person_id
    or d.visit_detail_start_datetime < v.visit_start_datetime
    or d.visit_detail_end_datetime > v.visit_end_datetime
