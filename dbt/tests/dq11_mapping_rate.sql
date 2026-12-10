{{ config(tags=['dq11']) }}
-- DQ-11: every OMOP table of a gated source maps at least 98% of its records (records coded
-- only in a licence-restricted vocabulary aside, ADR-009; gated sources, ADR-010). A publish
-- gate, run by `make cdm-gate`, not by `make cdm-build`: unmapped codes do not stop the build.
select source, cdm_table, rate
from {{ ref('mapping_rate') }}
where gated and rate < 0.98
