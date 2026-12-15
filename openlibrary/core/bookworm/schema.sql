-- BookWorm / v2 schema (proof of concept).
--
-- These tables live in a SEPARATE logical database (`bookworm`) from the main
-- Open Library database. The boundary is a one-way door: a v2 row references a
-- Catalog record (Work/Edition/Author) by its key STRING only. There is
-- deliberately no foreign key or join to the main database, so the `bookworm`
-- database can later move to its own Postgres instance with no schema change.

-- One typed patch. `schema_id` is the declared JSON Schema $id, so the
-- Courier/Catalog dispatches on the self-describing record, not on the table.
CREATE TABLE IF NOT EXISTS patch (
    id          BIGSERIAL PRIMARY KEY,
    schema_id   TEXT NOT NULL,
    -- A Catalog reference as a plain key-string (e.g. '/works/OL1W'); never an FK.
    catalog_key TEXT,
    record      JSONB NOT NULL,
    created     TIMESTAMPTZ NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
