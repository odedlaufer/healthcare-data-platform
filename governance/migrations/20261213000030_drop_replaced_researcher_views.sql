-- migrate:up
-- The researcher views by month were replaced by coarser ones that keep their figures above
-- the small-cell threshold (researcher_readmissions_by_year, researcher_ed_visits_by_hour);
-- dbt does not drop a view whose model is gone.
SET LOCAL ROLE engineer;
DROP VIEW IF EXISTS marts.researcher_readmissions_by_month;
DROP VIEW IF EXISTS marts.researcher_ed_visits_by_month;
RESET ROLE;

-- migrate:down
-- Nothing to restore: the dbt project of that time recreates them.
SELECT 1;
