CREATE TABLE ratings (
    username text NOT NULL,
    work_id integer NOT NULL,
    rating integer,
    edition_id integer default null,
    updated timestamp without time zone default (current_timestamp at time zone 'utc'),
    created timestamp without time zone default (current_timestamp at time zone 'utc'),
    primary key (username, work_id)
);
CREATE INDEX ratings_work_id_idx ON ratings (work_id);

CREATE TABLE follows (
    subscriber text NOT NULL,
    publisher text NOT NULL,
    disabled BOOLEAN DEFAULT FALSE,
    updated timestamp without time zone default (current_timestamp at time zone 'utc'),
    created timestamp without time zone default (current_timestamp at time zone 'utc'),
    primary key (subscriber, publisher)
);
CREATE TABLE likes (
    username    TEXT        NOT NULL,
    key         TEXT        NOT NULL,   -- full infogami key, e.g. /works/OL123W
    value       SMALLINT    NOT NULL DEFAULT 1 CHECK (value IN (1, -1)),
    created     TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP,
    modified    TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (username, key)
);
CREATE INDEX likes_key_idx      ON likes (key);
CREATE INDEX likes_username_idx ON likes (username);

CREATE INDEX subscriber_idx ON follows (subscriber);
CREATE INDEX publisher_idx ON follows (publisher);

CREATE TABLE booknotes (
    username text NOT NULL,
    work_id integer NOT NULL,
    edition_id integer NOT NULL default -1,
    notes text NOT NULL,
    updated timestamp without time zone default (current_timestamp at time zone 'utc'),
    created timestamp without time zone default (current_timestamp at time zone 'utc'),
    primary key (username, work_id, edition_id)
);
CREATE INDEX booknotes_work_id_idx ON booknotes (work_id);

CREATE TABLE bookshelves (
    id serial not null primary key,
    name text,
    description text default null,
    archived BOOLEAN DEFAULT FALSE,
    updated timestamp without time zone default (current_timestamp at time zone 'utc'),
    created timestamp without time zone default (current_timestamp at time zone 'utc')
);

CREATE TABLE bookshelves_books (
    username text NOT NULL,
    work_id integer NOT NULL,
    bookshelf_id INTEGER references bookshelves(id) ON DELETE CASCADE ON UPDATE CASCADE,
    edition_id integer default null,
    private BOOLEAN,
    updated timestamp without time zone default (current_timestamp at time zone 'utc'),
    created timestamp without time zone default (current_timestamp at time zone 'utc'),
    primary key (username, work_id, bookshelf_id)
);
CREATE INDEX bookshelves_books_work_id_idx ON bookshelves_books (work_id);
CREATE INDEX bookshelves_books_updated_idx ON bookshelves_books (updated);
CREATE INDEX bookshelves_books_created_idx ON bookshelves_books (created);
INSERT INTO bookshelves (name, description) VALUES ('Want to Read', 'A list of books I want to read');
INSERT INTO bookshelves (name, description) VALUES ('Currently Reading', 'A list of books I am currently reading');
INSERT INTO bookshelves (name, description) VALUES ('Already Read', 'A list of books I have finished reading');
INSERT INTO bookshelves (name, description) VALUES ('Stopped Reading', 'A list of books I have stopped reading');

CREATE TABLE bookshelves_events (
    id serial primary key,
    username text not null,
    work_id integer not null,
    edition_id integer not null,
    event_type integer not null,
    event_date text not null,
    data json,
    updated timestamp without time zone default (current_timestamp at time zone 'utc'),
    created timestamp without time zone default (current_timestamp at time zone 'utc')
);

-- Multi-index optimized to fetch a specific user's check-ins
CREATE INDEX bookshelves_events_user_checkins_idx
    ON bookshelves_events (username, work_id, event_type DESC, event_date DESC);

CREATE TABLE observations (
    work_id INTEGER not null,
    edition_id INTEGER default -1,
    username text not null,
    observation_type INTEGER not null,
    observation_value INTEGER not null,
    created timestamp without time zone default (current_timestamp at time zone 'utc'),
    primary key (work_id, edition_id, username, observation_value, observation_type)
);
CREATE INDEX observations_username_idx ON observations (username);

CREATE TABLE community_edits_queue (
    id serial not null primary key,
    title text,
    submitter text not null,
    reviewer text default null,
    url text not null,
    mr_type int not null default 1,
    status int not null default 1,
    comments json,
    created timestamp without time zone default (current_timestamp at time zone 'utc'),
    updated timestamp without time zone default (current_timestamp at time zone 'utc')
);

CREATE INDEX community_edits_queue_updated_idx ON community_edits_queue (updated);

CREATE TABLE yearly_reading_goals (
    username text not null,
    year integer not null,
    target integer not null,
    created timestamp without time zone default (current_timestamp at time zone 'utc'),
    updated timestamp without time zone default (current_timestamp at time zone 'utc'),
    primary key (username, year)
);

CREATE TABLE wikidata (
    id text not null primary key,
    data json,
    updated timestamp without time zone default (current_timestamp at time zone 'utc')
);

CREATE TABLE bestbooks (
    award_id serial not null primary key,
    username text not null,
    work_id integer not null,
    edition_id integer default null,
    topic text not null,
    comment text not null,
    created timestamp without time zone default (current_timestamp at time zone 'utc'),
    updated timestamp without time zone default (current_timestamp at time zone 'utc'),
    UNIQUE (username, work_id),
    UNIQUE (username, topic)
);

CREATE INDEX bestbooks_username ON bestbooks (username);
CREATE INDEX bestbooks_work ON bestbooks (work_id);
CREATE INDEX bestbooks_topic ON bestbooks (topic);

CREATE TABLE acquisitions (
    id serial primary key,
    work_id integer not null,
    edition_id integer not null,
    provider_name text not null,
    local_id text not null,
    -- provider metadata blob: prices, formats, urls, etc.
    data jsonb not null,
    created timestamp without time zone default (current_timestamp at time zone 'utc'),
    updated timestamp without time zone default (current_timestamp at time zone 'utc'),
    UNIQUE (local_id, provider_name)
);

CREATE INDEX acquisitions_work_id_idx ON acquisitions (work_id);
CREATE INDEX acquisitions_edition_id_idx ON acquisitions (edition_id);
CREATE INDEX acquisitions_updated_idx ON acquisitions (updated);

-- BookWorm feed registry (#12844): provider feeds ingested + per-feed cursor +
-- connector config (data blob: id_strategy, cursor_style). In the OL db for v1;
-- moves to a dedicated bookworm db later.
CREATE TABLE feed_registry (
    id serial primary key,
    provider_name text not null,
    feed_type text not null default 'opds',
    url text not null,
    -- processing cursor: newest record modified-timestamp harvested so far
    last_updated timestamp without time zone default null,
    data jsonb not null default '{}'::jsonb,
    created timestamp without time zone default (current_timestamp at time zone 'utc'),
    updated timestamp without time zone default (current_timestamp at time zone 'utc'),
    UNIQUE (provider_name, url)
);

CREATE INDEX feed_registry_provider_name ON feed_registry (provider_name);

-- A patron's OAuth grant at each trusted book provider (#13685). One row per
-- (username, provider_name); both tokens are Fernet-encrypted at rest with the
-- same secret the S3 keys use. `UNIQUE (username, provider_name)` is
-- load-bearing, not merely a constraint: ProviderToken.upsert is an
-- `ON CONFLICT (username, provider_name) DO UPDATE`, which needs this index to
-- resolve against.
--
-- No separate index on `username`: that UNIQUE constraint's index already
-- serves the `WHERE username=$username` lookup get_providers() does, because
-- username is its leading column.
--
-- This file is applied at database INIT only, and Open Library has no
-- DDL-migration mechanism (everything under scripts/migrations/ migrates data).
-- An existing database gets this table when an operator runs the statement by
-- hand. The copy that has actually been executed is POSTGRES_DDL in
-- openlibrary/tests/core/test_provider_tokens.py, and a test in that file
-- asserts the two have not drifted apart.
CREATE TABLE provider_tokens (
    id serial primary key,
    username text not null,
    provider_name text not null,
    access_token text not null,
    refresh_token text default null,
    expires timestamp without time zone default null,
    scope text not null default '',
    created timestamp without time zone default (current_timestamp at time zone 'utc'),
    updated timestamp without time zone default (current_timestamp at time zone 'utc'),
    UNIQUE (username, provider_name)
);

-- Weekly Prompt community feature (#14776, part of #12858). A staff-curated
-- prompt and the books patrons nominate to it. In the OL db for v1, following
-- the feed_registry / provider_tokens precedent; may move to a dedicated
-- community db later.
--
-- The active prompt is the most recent one whose `created` has passed -- no
-- "active" flag -- so staff schedule a prompt by inserting it with a future
-- `created` and it goes live on its own.
--
-- This file is applied at database INIT only, and Open Library has no
-- DDL-migration mechanism (everything under scripts/migrations/ migrates data).
-- An existing database gets these tables when an operator runs the statements
-- by hand. This file is the single source of truth for the DDL: the integration
-- tests load it directly (openlibrary/tests/core/conftest.py), and the no-DB
-- tests in openlibrary/tests/core/test_weekly_prompt.py assert that it declares
-- both tables and the load-bearing UNIQUE/foreign-key constraints.
CREATE TABLE weekly_prompt (
    id serial primary key,
    title text not null,
    description text not null default '',
    creator_username text not null,
    created timestamp without time zone default (current_timestamp at time zone 'utc')
);

CREATE INDEX weekly_prompt_created ON weekly_prompt (created);

-- A book nominated to a prompt. `work_key` is stored as nominated and resolved
-- through its redirect chain on READ (see openlibrary/core/weekly_prompt.py),
-- so a nomination survives a later work merge rather than orphaning on the dead
-- key -- the gap called out for `likes` in openlibrary/core/likes.py. The
-- title/cover_id/ebook_access columns cache display fields so the widget needs
-- no per-book lookup. `UNIQUE (prompt_id, work_key, submitter_username)` is
-- load-bearing: it is the ON CONFLICT target that makes a repeat nomination a
-- no-op rather than a duplicate row.
CREATE TABLE prompt_submission (
    id serial primary key,
    prompt_id integer not null references weekly_prompt (id),
    work_key text not null,
    edition_key text default null,
    submitter_username text not null,
    title text default null,
    cover_id integer default null,
    ebook_access text default null,
    created timestamp without time zone default (current_timestamp at time zone 'utc'),
    UNIQUE (prompt_id, work_key, submitter_username)
);

CREATE INDEX prompt_submission_prompt_id ON prompt_submission (prompt_id);
