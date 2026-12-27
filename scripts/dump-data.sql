-- The Infobase data table, the input of `oldump.py cdump`: a row for each revision of each document.
-- The row limit, a number or ALL, is the psql variable `limit`.
-- To run locally:
--     docker compose exec web psql -h db --set=limit=1000 -f scripts/dump-data.sql
COPY (
  SELECT
    thing_id,
    revision,
    data
  FROM data
  LIMIT :limit -- noqa: AM09
) TO stdout
