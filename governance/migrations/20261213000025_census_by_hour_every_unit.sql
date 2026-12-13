-- migrate:up
-- census.census_by_hour with a row for every unit in every hour, 0 included: a unit with no
-- one in it had no row, so a chart joined its points across the empty hours and showed beds
-- occupied that were not (FR-ADT5).
SET LOCAL ROLE engineer;

CREATE OR REPLACE VIEW census.census_by_hour AS
WITH bounds AS (
    SELECT date_trunc('hour', min(from_at)) AS first_hour,
           date_trunc('hour', max(coalesce(to_at, from_at))) AS last_hour
    FROM census.bed_history
),
hours AS (
    SELECT generate_series(first_hour, last_hour, interval '1 hour') AS hour FROM bounds
),
units AS (
    SELECT DISTINCT unit FROM census.bed_history
)
SELECT h.hour, u.unit,
       count(b.visit_id) FILTER (WHERE b.from_at < h.hour + interval '1 hour'
                                   AND coalesce(b.to_at, 'infinity') > h.hour)::integer AS occupied,
       count(b.visit_id) FILTER (WHERE b.from_at >= h.hour
                                   AND b.from_at < h.hour + interval '1 hour')::integer AS arrivals,
       count(b.visit_id) FILTER (WHERE b.to_at >= h.hour
                                   AND b.to_at < h.hour + interval '1 hour')::integer AS departures
FROM hours h
CROSS JOIN units u
LEFT JOIN census.bed_history b
  ON b.unit = u.unit
 AND b.from_at < h.hour + interval '1 hour'
 AND coalesce(b.to_at, 'infinity') >= h.hour
GROUP BY h.hour, u.unit;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE engineer;
CREATE OR REPLACE VIEW census.census_by_hour AS
WITH bounds AS (
    SELECT date_trunc('hour', min(from_at)) AS first_hour,
           date_trunc('hour', max(coalesce(to_at, from_at))) AS last_hour
    FROM census.bed_history
),
hours AS (
    SELECT generate_series(first_hour, last_hour, interval '1 hour') AS hour FROM bounds
)
SELECT h.hour, b.unit,
       count(*) FILTER (WHERE b.from_at < h.hour + interval '1 hour'
                          AND coalesce(b.to_at, 'infinity') > h.hour)::integer AS occupied,
       count(*) FILTER (WHERE b.from_at >= h.hour AND b.from_at < h.hour + interval '1 hour')::integer
           AS arrivals,
       count(*) FILTER (WHERE b.to_at >= h.hour AND b.to_at < h.hour + interval '1 hour')::integer
           AS departures
FROM hours h
JOIN census.bed_history b
  ON b.from_at < h.hour + interval '1 hour' AND coalesce(b.to_at, 'infinity') >= h.hour
GROUP BY h.hour, b.unit;
RESET ROLE;
