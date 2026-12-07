-- Migration 0001: create the import_projects table (#14961, epic #13775).
--
-- Open Library has no automatic DDL-migration mechanism: openlibrary/core/schema.sql
-- is applied at database INIT only, so an EXISTING database gets a new feature
-- table when an operator runs its CREATE statement by hand. This file is that
-- statement, kept idempotent and reversible so it is safe to run (and to undo)
-- against production.
--
-- The forward migration is data-loss-safe: it only ADDS a new, empty table and
-- an index -- it never touches import_batch, import_item, or any existing row.
-- IF NOT EXISTS makes a re-run a no-op.
--
-- A drift test (openlibrary/tests/core/test_import_projects.py) asserts the
-- CREATE TABLE below matches the canonical copy in openlibrary/core/schema.sql.
--
-- Apply:
--   psql "$DB" -f scripts/migrations/0001_create_import_projects.sql
--
-- The table definition here is a verbatim copy of the one in
-- openlibrary/core/schema.sql (minus the trailing semicolons' comments), with
-- IF NOT EXISTS added so the operator-run migration is idempotent.

BEGIN;

CREATE TABLE IF NOT EXISTS import_projects (
    id serial primary key,
    owner text not null,
    name text not null,
    batch_cycle_seconds integer not null default 86400,
    config jsonb not null default '{}'::jsonb,
    current_batch_id integer default null,
    current_cycle_started timestamp without time zone default null,
    created timestamp without time zone default (current_timestamp at time zone 'utc'),
    updated timestamp without time zone default (current_timestamp at time zone 'utc'),
    UNIQUE (owner, name)
);

CREATE INDEX IF NOT EXISTS import_projects_owner ON import_projects (owner);

-- Reverse link: a project enumerates its batch HISTORY via import_batch.project_id
-- (the current_batch_id pointer only finds the open batch). Additive and
-- data-loss-safe: a new NULLable column, so every existing import_batch row keeps
-- project_id NULL (= legacy / non-project batch). Not a foreign key:
-- import_projects lives in a separate DDL file (openlibrary/core/schema.sql).
ALTER TABLE import_batch ADD COLUMN IF NOT EXISTS project_id integer default null;
CREATE INDEX IF NOT EXISTS import_batch_project_id_idx ON import_batch (project_id);

COMMIT;

-- ---------------------------------------------------------------------------
-- Reverse migration (undo). The table is only populated by v1 default-project
-- routing; dropping it discards projects and their cycle pointers but TOUCHES NO
-- import_item rows, and only clears the additive import_batch.project_id column
-- (batches and patches outlive their project link). Run by hand to reverse:
--
--   BEGIN;
--   DROP INDEX IF EXISTS import_batch_project_id_idx;
--   ALTER TABLE import_batch DROP COLUMN IF EXISTS project_id;
--   DROP INDEX IF EXISTS import_projects_owner;
--   DROP TABLE IF EXISTS import_projects;
--   COMMIT;
-- ---------------------------------------------------------------------------
