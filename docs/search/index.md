# Solr

Apache Solr 10 is Open Library's search index. It powers all search pages, the Public Search API, subject pages, and OPDS feeds. The index stores denormalized Work documents (with embedded edition data) and separate Author, Subject, and List documents.

## Production Architecture

Three Solr nodes, load-balanced via HAProxy:

| Host | Role | Weight |
|------|------|--------|
| `ol-solr0.us.archive.org:8983` | Primary production | 60 |
| `ol-solr2.us.archive.org:8983` | Secondary production | 60 |
| `ol-solr1.us.archive.org:8983` | Staging (disabled in haproxy.cfg) | — |

- HAProxy listens at port **8984**, balances with `leastconn`
- Health check: `GET /solr/openlibrary/admin/ping`
- Index size: ~80 GB
- Core name: `openlibrary`
- Config: `conf/solr/haproxy.cfg`

Local dev runs a single Solr container at `http://localhost:8983`. The `OL_SOLR_BASE_URL` env var overrides the config-file value.

## Key Files

| File | What it does |
|------|-------------|
| `conf/solr/conf/managed-schema.xml` | Field definitions, field types, copy-fields. The schema. |
| `conf/solr/conf/solrconfig.xml` | Query handlers, cache config, update processors. |
| `conf/solr/conf/enumsConfig.xml` | `ebookAccess` enum definition. |
| `conf/solr/conf/synonyms.txt` | Query-time synonyms applied at search (not index) time. |
| `conf/solr/haproxy.cfg` | Production load balancer config — source of truth for host topology. |
| `openlibrary/solr/update.py` | Main entry point: `update_keys()` dispatches to typed updaters. |
| `openlibrary/solr/utils.py` | `SolrUpdateRequest`, `solr_update()`, `get_solr_base_url()`, `solr_next` flag. |
| `openlibrary/solr/data_provider.py` | Fetches OL DB data during indexing: docs, editions, ratings, reading log, IA metadata, trending. |
| `openlibrary/solr/updater/abstract.py` | `AbstractSolrUpdater` and `AbstractSolrBuilder` base classes. |
| `openlibrary/solr/updater/work.py` | `WorkSolrBuilder` + `WorkSolrUpdater` — the most complex updater (678 lines). |
| `openlibrary/solr/updater/edition.py` | `EditionSolrBuilder` + `EditionSolrUpdater` — orphaned edition handling, nested doc construction. |
| `openlibrary/solr/updater/author.py` | `AuthorSolrBuilder` + `AuthorSolrUpdater` — uniquely queries Solr to aggregate work stats. |
| `openlibrary/solr/updater/list.py` | `ListSolrUpdater`. |
| `openlibrary/plugins/worksearch/code.py` | Search query preparation, facet handling, web.py route handlers (1251 lines). |
| `openlibrary/plugins/worksearch/subjects.py` | `/subjects/{key}` page data and `SubjectPseudoKey` logic. |
| `openlibrary/plugins/worksearch/schemes/works.py` | `WorkSearchScheme` — all fields, sorts, facets, query rewriting. |
| `openlibrary/plugins/worksearch/schemes/authors.py` | `AuthorSearchScheme`. |
| `openlibrary/plugins/worksearch/schemes/editions.py` | `EditionSearchScheme` — for the edition block-join subquery. |
| `openlibrary/fastapi/search.py` | FastAPI endpoint definitions: `/search.json`, `/search/carousels.json`, etc. |
| `scripts/solr_updater/solr_updater.py` | The long-running daemon that reads edits from the `transaction` table and calls `update_keys()`. |
| `scripts/solr_updater/trending_updater.py` | Hourly job that writes trending scores into Solr from the page view store. |
| `scripts/solr_builder/` | Full reindex pipeline (Jenkins + Docker). |
| `docker/ol-solr-updater-start.sh` | Entrypoint for the `solr-updater` container. Starts `solr_updater.py`. |

## How It Works

### Document types

Solr stores four document types in the single `openlibrary` core, distinguished by the `type` field:

| Type | Key format | Indexed by |
|------|-----------|-----------|
| `work` | `/works/OL123W` | `WorkSolrUpdater` |
| `work` (orphaned edition) | `/works/OL123M` (fake key) | `WorkSolrUpdater` via fake-work path |
| `author` | `/authors/OL123A` | `AuthorSolrUpdater` |
| `list` | `/lists/OL123L` | `ListSolrUpdater` |

Subjects are **not stored as documents**. They are derived at query time from work `subject_facet` values by the `SubjectSearchScheme`.

### The solr-updater daemon

`scripts/solr_updater/solr_updater.py` is a long-running daemon that keeps the index current:

It reads Infobase's `transaction` table directly (`scripts/solr_updater/transaction_log.py`). Each row lists the keys and revisions a save changed; the previous revision in `data` gives the keys a document stopped referencing (e.g. the work an edition moved away from). Transaction ids are handed out before commit, so ids that aren't visible yet are re-read until they commit or are rolled back. Each batch logs how far behind the newest edit it is.

Its offset is saved as JSON in its state file (`STATE_FILE`: `/solr-updater-data/solr-update.transactions-offset.json`, or `solr-next-update.offset` for `solr-next-updater`), e.g. `{"transaction": 4027, "force_update": 6}`. To choose where it starts, write a UTC date or datetime, or an old Infobase log offset (`YYYY-MM-DD:N`) for its day, to that file before starting it; the Solr reindex steps do this for `solr-next-updater`. With no state file, `--initial-state` sets the start, in the same formats; otherwise it is the beginning of today. With `--once`, it exits when it has caught up instead of waiting for more edits.

**Admin force-updates** (`/admin/solr`) overwrite the `solr-force-update` store document. The document also keeps the last 100 requests with an increasing `seq`, and the updater remembers the last `seq` it indexed, so it doesn't miss an overwritten request and never writes to the database.

Trending scores come from a separate hourly job, `trending_updater.py`, which reads the page view store (`scripts/drain_pageviews.py`) and writes them into Solr.

The `docker/ol-solr-updater-start.sh` entrypoint starts `solr_updater.py`. When `OSP_DUMP=1` is set (production only), it first downloads the OSP (Open Syllabus Project) dump from IA to `/solr-updater-data/osp_totals.db`.

### Indexing flow

```
OL database (postgres/infobase)
    │
    │  solr-updater daemon
    │  reads the transaction table → extract changed keys
    ▼
openlibrary/solr/update.py → update_keys()
    │  runs [EditionSolrUpdater, WorkSolrUpdater, AuthorSolrUpdater, ListSolrUpdater]
    │  order matters (Edition before Work; Work embeds edition data)
    │
    │  per key: fetch document from data_provider
    │           run updater.update_key(doc) → SolrUpdateRequest
    │           accumulate adds/deletes
    ▼
openlibrary/solr/utils.py → solr_update()
    │  httpx2 POST to Solr /update?commit=true with JSON body
    ▼
Solr (ol-solr0 / ol-solr2 via HAProxy port 8984)
```

Key behaviors in `update_keys()`:
- **Redirect handling**: if a key resolves to `/type/redirect`, the original key is deleted and the redirect target is indexed instead.
- **Deleted records**: `/type/delete` → queue for deletion.
- **Fake work keys**: a key matching `/works/OL123M` is a fake work created for an orphaned edition; the real book key `/books/OL123M` is fetched instead.
- **Cascading**: an `EditionSolrUpdater.update_key()` call returns the parent work's key in `new_keys`, so the work also gets re-indexed.

### WorkSolrBuilder (work.py)

`WorkSolrBuilder.build()` assembles the full work document by:
1. Running `AbstractSolrBuilder.build()` — introspects all non-`_` properties, skips `None` and empty iterables, converts `EbookAccess` to string.
2. `build_identifiers()` — merges `id_*` identifiers from all editions (e.g. `id_project_gutenberg`, `id_librivox`).
3. `build_subjects()` — maps `work.subjects` → `subject`, `subject_facet`, `subject_key`; same for `subject_people`, `subject_places`, `subject_times`.
4. `build_legacy_ia_fields()` — collects `ia_box_id` from editions.
5. `build_ratings()` — calls `data_provider.get_work_ratings()` → `WorkRatingsSummary`.
6. `build_reading_log()` — calls `data_provider.get_work_reading_log()`.
7. Merges `self._trending_data` (hourly/daily score fields).

**Key work fields computed:**

| Field | Source | Notes |
|-------|--------|-------|
| `seed` | work key + edition keys + author keys + subject keys | Used for list membership queries |
| `title_sort` | `sort_title(title, subtitle)` | Articles moved to end: "The Great Gatsby" → "Great Gatsby, The" |
| `alternative_title` | work + all editions + translation_of | Union of all titles |
| `edition_count` | `len(editions)` | |
| `first_publish_year` | `min(publish_year for all editions)` | |
| `number_of_pages_median` | `ceil(median(pages for all editions))` | |
| `ebook_access` | `max(e.ebook_access for all editions)` | Best access level across all editions |
| `ia` | IA editions, sorted: public first, non-goog before goog | |
| `lending_edition_s` | first borrowable/public IA edition OLID | Deprecated; will be removed |
| `lending_identifier_s` | first borrowable/public IA identifier | Deprecated; will be removed |
| `printdisabled_s` | semicolon-joined OLIDs of printdisabled editions | Deprecated; will be removed |
| `author_facet` | `["{OL key} {author name}", ...]` | Format required by `read_author_facet()` |
| `osp_count` | Open Syllabus Project lookup by work key | From `osp_totals.db` |

### EditionSolrBuilder (edition.py)

Editions are indexed as **nested Solr documents** within their parent work via block-join. `EditionSolrBuilder.build()` produces a flat dict (no None/empty values) with:

- `key`, `work_key` (OLIDs without `/books/` prefix), `type: "edition"`
- `title`, `subtitle`, `alternative_title` (all titles + `work_titles` + `other_titles`), `chapter` (table of contents entries — format: `"{OLID} | {label} | {title} | {pagenum}"`)
- `cover_i` (first non-(-1) cover ID), `language` (3-letter codes from `/languages/` keys)
- `author_name`, `author_key`, `author_alternative_name`, `author_facet` — **duplicated from the parent work**
- `publisher` (sine nomine → "Sine nomine"), `format` (physical_format), `publish_date`, `publish_year`
- `isbn` — ISBN-10 and ISBN-13, with complementary conversions (`opposite_isbn()`); strips `_` and spaces
- `lccn`, `oclc`
- `ia`, `ia_collection` (excluding `fav-*`), `ia_box_id`
- Dynamic `id_*` fields from `edition.identifiers` (key sanitized: `.,()/:#` replaced with `_`)
- `ebook_access` (from `EbookAccess` enum), `ebook_provider`, `has_fulltext`, `public_scan_b`

**Orphaned edition handling**: `EditionSolrUpdater.update_key()` checks if the edition has a `works` field. If not, it returns the fake work key `/works/OL{id}M` in `new_keys`, and `WorkSolrUpdater` later picks that up and indexes the edition as a standalone work document.

### AuthorSolrBuilder (author.py)

`AuthorSolrUpdater` is unique: it **queries Solr** during indexing to aggregate statistics from all of the author's works. It uses the Solr JSON Facet API (`POST /query`) with:
- `q: "author_key:{OL author ID}"`, `fq: "type:work"`
- Facet sums for `ratings_count_1`-`5`, `readinglog_count`, `want_to_read_count`, etc.
- Facet terms for `subject_facet`, `time_facet`, `person_facet`, `place_facet`

The result feeds `AuthorSolrBuilder` to compute:
- `top_work` — title of the author's most-edition work
- `work_count` — total works in Solr
- `top_subjects` — up to 10 most frequent subjects across all works
- Aggregated reading log + ratings counts

### Edition block-join

Work documents in Solr embed a nested `editions` block via Solr's block-join feature. The `/search` page uses `editions:[subquery]` in `fl` to return per-work edition data in a single Solr query. `EditionSearchScheme` governs what edition fields are returned in that subquery. The `_root_` and `_nest_path_` fields in the schema support this.

### Availability (ebook_access)

The `ebook_access` field is a custom Solr enum type (`ebookAccessLevel`, defined in `enumsConfig.xml`). Values in ascending order: `protected` → `printdisabled` → `borrowable` → `public`.

The enum is **sortable** — Solr can range-query it. This is how availability filters work:

| UI filter | Solr filter query |
|-----------|-------------------|
| "Readable online" | `ebook_access:[borrowable TO *]` (via `has_fulltext=true`) |
| "Borrow online" | `ebook_access:[borrowable TO borrowable]` |
| "Free to read" | `ebook_access:public` (via `public_scan=true`) |

`AVAILABILITY_TO_PARAMS` in `worksearch/code.py` **must stay in sync** with the JS `constants.js` file — both encode the same mapping from UI filter names to Solr `fq` clauses.

### Trending fields

`trending_updater.py` writes two fields, from user views of each work's work and edition pages:
- `trending_score_hourly_sum` — views in the last 24 hours
- `trending_z_score` — how far that is above the work's usual day over the last 7 days

The `trending_score_hourly_0`–`23` and `trending_score_daily_0`–`6` fields are left from an older updater and no longer written.

All trending fields are `indexed=false, stored=false` in the schema — they are **not searchable or retrievable**. They are used only in `sort` and `function` queries (e.g. `sort=def(trending_z_score, 0) desc`).

### `solr_next` flag

`get_solr_next()` in `utils.py` returns a boolean. Used during schema migrations: new code can conditionally write new fields only when the flag is set, allowing a reindex to complete before the flag is flipped in production.

## Schema Field Types

Key field types in `managed-schema.xml`:

| Type | Usage | Analyzer |
|------|-------|---------|
| `string` | Exact-match fields: facets, keys, IDs, enums | None (verbatim) |
| `text_en_splitting` | English full-text: title, subject, publisher | Tokenize → English stop words → Porter stemming |
| `text_general` | Multi-language text: contributor, lccn | Tokenize → standard stop words → lowercase; query-time synonyms |
| `text_international` | Author names | Tokenize → ICU folding (accent-insensitive) |
| `text_international_sort` | Sort fields for author names, title | ICU collation (no analyzer allowed) |
| `ebookAccessLevel` | `ebook_access` | Custom Solr enum — `enumsConfig.xml` |
| `pint`, `pfloat`, `plong` | Numeric: edition_count, ratings, years | KD-tree point fields; docValues enabled by default |
| `random` | `random_*` dynamic fields | RandomSortField — time-seeded random sorts |

Notable dynamic field patterns:
- `id_*` → `string` multiValued=true — for custom identifiers (e.g. `id_project_gutenberg`)
- `random_*` → random sort field — used for `sort=random.hourly` (e.g. `random_{YYYYMMDTHH} asc`)
- `*_s` → string, `*_i` → pint, `*_b` → boolean, `*_f` → pfloat

**Copy-fields**: Solr copies field values at index time (not stored, just indexed):
- `title` → `title_suggest` (3.4 GB; noted as TODO: unused internally)
- `publisher` → `publisher_facet`; `subject/place/person/time` → their `*_facet` equivalents
- Most text fields → `text` (the catch-all field)
- `name` → `name_sort` (for author sort)

## Search Endpoints

All `*.json` endpoints are defined in `openlibrary/fastapi/search.py`, served by FastAPI (the primary server on port 8080 in local dev; port 18080 behind the site proxy in production/staging).

| Endpoint | Handler | Purpose |
|----------|---------|---------|
| `GET /search.json` | `search_json()` | Primary work/book search API. Facets disabled (speed). Public docs: `https://openlibrary.org/dev/docs/api/search` (also returned in every response as `documentation_url`). |
| `GET /search/subjects.json` | `search_subjects_json()` | Subject search. Returns `type` and `count` compat fields. |
| `GET /search/authors.json` | `search_authors_json()` | Author search. Strips `/authors/` prefix from key. |
| `GET /search/lists.json` | `search_lists_json()` | List search. `?api=next` for new response shape. |
| `GET /search/inside.json` | `search_inside_json()` | Fulltext (inside-book) search. |
| `POST /search/carousels.json` | `search_carousels_json()` | Up to 20 queries in one call. Used by OPDS. Max 20. (PR #12987) |
| `GET /search` (HTML) | `search` in `worksearch/code.py` | Search results page — facets, ISBN redirect, spellcheck. |
| `GET /subjects/{key}` | `subjects` in `worksearch/subjects.py` | Subject page: works list + related subjects. |
| `GET /search/inside` | `search_inside()` in `fastapi/search.py` | Full-text search inside books (HTML). |
| `GET /search/subjects` (HTML) | `search_subjects()` in `fastapi/search.py` | Subject search page. web.py's `subject_search` renders the same template until production routes it. |
| `GET /search/authors` | `author_search` in `worksearch/code.py` | Author search (HTML). |
| `GET /advancedsearch` | `advancedsearch` in `worksearch/code.py` | Advanced search form (HTML). |

### `search.json` parameters

| Param | Notes |
|-------|-------|
| `q` | Main query. ISBN queries auto-detected and normalized by `WorkSearchScheme`. |
| `title`, `author`, `subject`, `place`, `person`, `time`, `publisher`, `isbn` | Field-specific filters. Author accepts `OL123A` key or name string. |
| `has_fulltext` | `true`/`false` → `ebook_access:[borrowable TO *]` |
| `public_scan` | `true`/`false` → `ebook_access:public` |
| `language` | 3-letter ISO codes. Multiple values OR'd. |
| `author_key` | OL author key (e.g. `OL1394244A`). |
| `subject_facet`, `person_facet`, `place_facet`, `time_facet`, `publisher_facet` | Facet filters. |
| `first_publish_year` | Year filter. |
| `sort` | See sort options below. |
| `fields` | Comma-separated. Defaults to `WorkSearchScheme.default_fetched_fields`. |
| `page`, `limit`, `offset` | Pagination. |

### Sort options

Valid values for `sort=` parameter (from `WorkSearchScheme.sorts`):

| Value | Solr sort |
|-------|-----------|
| `editions` | `edition_count desc` |
| `old` | `def(first_publish_year, 9999) asc` |
| `new` | `first_publish_year desc` |
| `title` | `title_sort asc` |
| `rating` / `rating asc` / `rating desc` | `ratings_sortable` |
| `readinglog` | `readinglog_count desc` |
| `want_to_read`, `currently_reading`, `already_read`, `stopped_reading` | Respective count fields desc |
| `trending` / `trending asc/desc` | `def(trending_z_score, 0)` |
| `trending_score_hourly_sum` | 24h pageview sum |
| `ebook_access` | Enum value (public first) |
| `lcc_sort` / `ddc_sort` | Library classification |
| `osp_count` | Open Syllabus Project citation count |
| `key` | `/works/OL...` key alphabetically |
| `random` | `random_1 asc` |
| `random.hourly` | `random_{YYYYMMDTHH} asc` — hourly-seeded random |
| `random.daily` | `random_{YYYYMMDD} asc` — daily-seeded random |
| `scans` | `ebook_count_i desc` (legacy) |

### Querying editions

**You cannot search editions directly.** `EditionSearchScheme` has the comment *"Kind of mostly a stub for now since you can't really search editions directly"* and its `universe = frozenset(["type:work"])` — it still filters to works, same as `WorkSearchScheme`. There is no `/editions/search.json` endpoint.

Editions are nested documents; access them via:
- `fl=editions:[subquery]` in a work query — block-join child query returns edition fields alongside each work
- `q=edition.isbn:1234567890` — the `edition.` prefix is stripped by `WorkSearchScheme.q_to_solr_params()` and passed as a block-join subquery filter
- Direct Solr: `{!child of=type:work}isbn:1234567890`

### `like:` — more like this

`q=like:OL123W` returns works similar to a given work, via Solr's [more-like-this query
parser](https://solr.apache.org/guide/solr/latest/query-guide/other-parsers.html#more-like-this-query-parser).
Both `like:OL123W` and `like:/works/OL123W` work, and several seeds can be combined
(`like:(OL1W OR OL2W)`) to mean "similar to any of these".

`like` is not a Solr field; it's listed in `WorkSearchScheme.query_only_fields` so the query parser
won't escape it, and `pop_mlt_seed_keys()` lifts it out of the parse tree in `q_to_solr_params()`
before the work and edition queries are built. It has to be lifted out because the `{!mlt ...}`
local-params syntax can't be nested inside the edismax query the rest of the tree becomes. It
returns as its own mandatory clause in `q`, so its similarity score adds to the usual edismax
boosts and it composes with other fields and facets (`like:OL123W language:eng`).

**The popularity prior is deliberately off for these queries.** `q_to_solr_params()` sets the edismax
`boost` (OL's edition-count/readinglog popularity function) to `None` whenever a `like:` clause is
present. That function is *additive* with the more-like-this score and of comparable magnitude, so
leaving it on ranks by fame rather than likeness. Measured on production before the fix: a linear
algebra textbook recommended *Eat That Frog!* and *Getting Things Done*, *Clean Code* recommended
*Harry Potter* and *The 48 Laws of Power*, and most seeds returned the same handful of bestsellers
whatever their subject. The `solr_boost` url param still overrides this, so a prior can be A/B'd —
but note a prior only a fifth of the original strength was already enough to push *Eat That Frog!*
back into a linear algebra result set.

**The tuning values in `MLT_LOCAL_PARAMS` are calibrated for the ~44M-work production index**, and
`mindf`/`maxdf` are absolute document counts, so they do not transfer to a smaller one. On a local
dev index no term clears `mindf=2000` and `like:` quietly returns nothing — pass `mlt_mindf=1` (the
`mlt_*` params, or the controls on /developers/more-like-this) while working locally.

Similarity is measured over the fields in `MLT_LOCAL_PARAMS['qf']`. Two things constrain that list:

- **The fields must be `stored`.** Lucene's `MoreLikeThis` reads the seed document's terms from term
  vectors when they exist and otherwise re-analyzes the stored value. The schema sets
  `termVectors` on nothing, so it always takes the stored-value path — which is why this feature
  needs **no reindex**, but also means the `*_facet`/`*_key` variants (`stored="false"`) can't be used.
- **`mintf` must be 1.** The parser's default of 2 discards almost every useful term, since a
  subject/person/place is typically listed once per work, giving it a term frequency of 1.
- **`title` must stay in `qf`.** It looks like noise next to `subject`, but dropping it stops a
  seed's own sequels and series from matching: without it *Dune* no longer finds *Dune Messiah*, and
  a linear algebra text returns *Kidney pathology*.
- **`boost=false`.** Weighting each extracted term by how distinctive it is lets one idiosyncratic
  subject heading outweigh broad agreement; unweighted, a work sharing many of the seed's terms
  wins. This is what turns *Dune* into the Dune series rather than assorted obscure SF.

Two behaviours worth knowing:

- The parser excludes its own seed from the results, but only its own, so with several seeds each
  would still match via the others' clauses. `build_mlt_query()` adds an explicit `-key:(...)` for
  every seed.
- A seed key that isn't in the index makes Solr reject the whole query with a 400 (`Could not fetch
  document with id [...]`); there is no tolerant mode. A `like:` value that doesn't name a work at
  all is turned into a match-nothing clause rather than an error.

### SearchScheme pattern

Each document type has a `SearchScheme` subclass in `openlibrary/plugins/worksearch/schemes/`:

- `default_fetched_fields` — Solr fields returned by default
- `facet_fields` — which fields get facet counts
- `facet_rewrites` — maps UI filter values to Solr `fq` clauses (e.g. `("public_scan","true")` → `"ebook_access:public"`)
- `field_name_map` — aliases: `author` → `author_name`, `title` → `alternative_title`, `trending` → `trending_z_score`, etc.
- `sorts` — valid sort options
- `transform_user_query()` — rewrites the luqum parse tree (ISBN normalization, LCC/DDC normalization, field name aliasing)
- `build_q_from_params()` — builds `q` from structured API params
- `q_to_solr_params()` — adds boosting, highlighting, edition subquery

`WorkSearchScheme` also handles `work.` and `edition.` field prefixes in queries, allowing users to target nested edition fields directly.

## Facets

Facets are returned on the HTML `/search` page; `search.json` disables them for performance.

| Facet field | Notes |
|-------------|-------|
| `has_fulltext` | Boolean. Drives availability filter. |
| `language` | 3-letter codes. Multiple facet values are OR'd (unlike most facets which AND). |
| `author_facet` | Format: `"OL123A Author Name"`. Parsed by `read_author_facet()` which splits at first space after the OL key. |
| `subject_facet` | Also used as a direct filter (`fq=subject_facet:...`). |
| `first_publish_year` | Integer year. |
| `publisher_facet` | Copy-field from `publisher`. |
| `person_facet` | Subjects that are people. |
| `place_facet` | Subjects that are places. |
| `time_facet` | Subjects that are time periods. |
| `public_scan_b` | Boolean — maps to `ebook_access:public`. |

`process_facet()` and `process_facet_counts()` in `worksearch/code.py` convert raw Solr facet responses into `(key, display_name, count)` tuples.

## solrconfig.xml: Commit Settings and Performance Flags

**`conf/solr/conf/solrconfig.xml`** governs runtime behavior. Key settings:

### Commit chain (how quickly edits appear in search)

| Setting | Value | Meaning |
|---------|-------|---------|
| `autoSoftCommit.maxTime` | 3000ms (default) | Changes become **visible to searches** every 3 seconds. Override via `solr.autoSoftCommit.maxTime` env var. |
| `autoCommit.maxTime` | 15000ms (default) | Durable flush to disk every 15 seconds. Override via `solr.autoCommit.maxTime`. |
| `autoCommit.openSearcher` | `false` | Hard commit does NOT immediately open a new searcher — visibility and durability are decoupled. |

Combined with solr-updater's 0–5s polling latency, end-to-end latency from an OL edit to appearing in search is **3–8 seconds** in the happy path.

### Caches

| Cache | size | autowarmCount | Notes |
|-------|------|--------------|-------|
| `filterCache` | 512 | 128 | Filter queries (`fq` clauses). See issue #11472 for production tuning discussion. |
| `queryResultCache` | 512 | 128 | Ordered doc ID lists by query+sort. |
| `documentCache` | 512 | 0 | Stored field sets by doc ID. No autowarm (IDs change on reopen). |
| `perSegFilter` | 10 | 10 | Block-join cache for edition nested docs. **Intentionally small** — may be a bottleneck on edition-heavy queries. |

`enableLazyFieldLoading=true` — only loads stored fields that appear in the `fl` request param. Significant perf gain when `fl` doesn't include large text fields.

`queryResultWindowSize=20` — prefetches ±20 docs around the requested page range.

### Searcher warming

On every new searcher open, Solr runs warming queries from the `newSearcher` listener in `solrconfig.xml`:
1. `q=harry potter` with all 9 facets (`language`, `subject_facet`, `author_facet`, `first_publish_year`, `has_fulltext`, `person_facet`, `place_facet`, `publisher_facet`, `time_facet`) — primes filterCache and queryResultCache for typical faceted search
2. `q=*:*` filtered to `author_key:OL2162284A` with subject facets — primes author-works page
3. `q=subject:"Reading Level-Grade 6"` filtered to `ebook_access:[printdisabled TO *]` — primes availability-filtered search

**The warming queries also document the exact facet sidebar format** — use `facet=true` + `facet.field=<name>` for each sidebar dimension, plus `rows=0` if you want only facets:
```
fq=type:work&facet=true&facet.field=language&facet.field=subject_facet&facet.limit=25&rows=0
```

`useColdSearcher=false` — blocks all requests until the new searcher finishes warming (protects against cold-cache spikes at the cost of momentary queuing on commit).

`maxWarmingSearchers=4` — up to 4 searchers can warm in parallel.

### Replication

`ReplicationHandler` supports leader/follower via env vars: `ol.replication.role.leader=true` or `ol.replication.role.follower=true`. Follower polls leader every **60 seconds** after commits, replicating after commit and on startup.

Production: ol-solr0 and ol-solr2 run as followers under HAProxy unless one is temporarily designated leader during a full reindex.

### Update processors

- `tolerant-chain` (`maxErrors=-1`) — a single malformed document never fails the whole batch
- `update.autoCreateFields=true` by default — schemaless mode ON; unknown fields get auto-typed rather than rejected. Can be disabled to enforce strict schema validation.

## Local Development

```bash
# Check Solr is running
curl "http://localhost:8983/solr/openlibrary/select?q=*:*&rows=0"

# Trigger a full reindex (wipes and rebuilds from DB — takes 10–30 min)
docker compose run --rm home make reindex-solr

# If schema mismatch after adding fields to managed-schema.xml:
docker compose stop solr
docker volume rm openlibrary_solr-data
docker compose up -d solr
docker compose run --rm home make reindex-solr

# Index a single work
docker compose run --rm home python -m openlibrary.solr.update --config conf/openlibrary.yml /works/OL45883W

# Check total indexed documents
curl "http://localhost:8983/solr/openlibrary/select?q=*:*&rows=0" | python3 -m json.tool | grep numFound

# Inspect a work document
curl "http://localhost:8983/solr/openlibrary/select?q=key:/works/OL45883W&rows=1&wt=json" | python3 -m json.tool

# Run a full-text search against Solr directly (bypassing the app)
curl "http://localhost:8983/solr/openlibrary/select?q=frankenstein&rows=3&wt=json" | python3 -m json.tool

# Print what a key would index (without sending to Solr)
docker compose run --rm home python -m openlibrary.solr.update --config conf/openlibrary.yml --update pprint /works/OL45883W
```

## Public Documentation

| Audience | URL | What's there |
|----------|-----|-------------|
| Developers (search.json API) | `https://openlibrary.org/dev/docs/api/search` | Embedded in every `search.json` response as `documentation_url`. FastAPI also serves OpenAPI at `/openapi.json`. |
| General users (search help) | `https://openlibrary.org/help/faq/search` | How to search on Open Library (FAQ page). **TODO: verify URL is current.** |
| Developers (full API) | `https://openlibrary.org/developers/api` | API overview including Books, Authors, Covers, Search, and Lists APIs. |

**Search syntax that works in `q=`**: Solr Lucene query syntax — field-qualified terms (`title:frankenstein`), boolean operators (`frankenstein AND shelley`), phrase queries (`"creature created"`), wildcards (`frank*`). The `WorkSearchScheme` also accepts field aliases (`author:shelley`, `subject:gothic`, `isbn:9780141439471`).

## Solr Reindex

### Local (development)

```bash
# Full reindex from DB (10–30 min)
docker compose run --rm home make reindex-solr

# If schema changed: reset volume first
docker compose stop solr && docker volume rm openlibrary_solr-data && docker compose up -d solr
docker compose run --rm home make reindex-solr
```

### Production

Production reindexes use the `ReplicationHandler` leader/follower setup in `solrconfig.xml`:

1. One node is designated **leader** (`ol.replication.role.leader=true`)
2. The full reindex runs against the leader (either via Jenkins job or manual trigger)
3. Followers (ol-solr0, ol-solr2) poll leader every **60 seconds** and replicate the committed index
4. HAProxy automatically routes traffic away from a node being reindexed if it fails the health check

Full process: see the [olsystem wiki: Solr Re-Indexing](https://github.com/internetarchive/olsystem/wiki/Solr-Re%E2%80%90Indexing#doing-a-full-solr-reindex) (requires IA staff access).

## Bugs & Known Issues

**Q: Books are in the DB but not appearing in search.**
Diagnosis: `curl "http://localhost:8983/solr/openlibrary/select?q=*:*&rows=0"` — if numFound is 0, the index is empty.
Fix: `docker compose run --rm home make reindex-solr`. If schema mismatch persists, reset the volume first.

**Q: `solr-updater` fails with "unknown field" errors.**
Cause: `managed-schema.xml` was updated but the running Solr core still has the old schema.
Fix: Restart Solr and reset the volume — it reloads the schema from the config directory on startup.

**Q: Local Solr exits with code 137 (OOM).**
Cause: Insufficient heap for the local container.
Fix: Add `-e SOLR_HEAP=512m` to the Docker run, or skip Solr if your feature doesn't need search.

**Q: `solr_next` flag — when do I use it?**
Use it when adding new schema fields that require a full reindex before they're active in production. New indexing code writes the new fields only when `solr_next=True`. Once the reindex completes and the flag is deployed, remove it.

**Q: A query that works on `/search` returns nothing from `search.json`.**
Common cause: the HTML search page applies additional query rewriting in `_prepare_solr_query_params()` in `worksearch/code.py`. Check there first.

**Q: `datetimestr_to_int()` in `work.py` has Python 2 syntax.**
Line 256: `except TypeError, ValueError:` — this is Python 2 multi-exception syntax. It causes `SyntaxError` under Python 3.12 when the full file is imported. See `conftest.py` workaround notes in the test suite.

**Q: Solr hangs or fails to start after modifying `managed-schema.xml`.**
See [#12952](https://github.com/internetarchive/openlibrary/issues/12952). Reset the volume.

## Product Direction

Active issues — check these before adding new Solr fields or modifying the schema:

| Issue | What | Priority |
|-------|------|---------|
| [#11650](https://github.com/internetarchive/openlibrary/issues/11650) | 2026 H1 Full Solr Reindex | P2 |
| [#12138](https://github.com/internetarchive/openlibrary/issues/12138) | Index OPDS feeds + pricing data from BWB/Lenny | P2 |
| [#7450](https://github.com/internetarchive/openlibrary/issues/7450) | Realtime book availability in Solr | Feature |
| [#9156](https://github.com/internetarchive/openlibrary/issues/9156) | Cover width/height fields (`cover_width`, `cover_height`) for CLS | P3 |
| [#12978](https://github.com/internetarchive/openlibrary/issues/12978) | Context-aware facet values API | P2 |
| [#11472](https://github.com/internetarchive/openlibrary/issues/11472) | Tune Solr cache configs | P2 |
| [#11695](https://github.com/internetarchive/openlibrary/issues/11695) | Deprecate/rename dynamic field declarations | P4 |
| [#7551](https://github.com/internetarchive/openlibrary/issues/7551) | English stemming applied to non-English author/title text | Bug |
| [#5393](https://github.com/internetarchive/openlibrary/issues/5393) | Stopword detection | P3 |
| [#12079](https://github.com/internetarchive/openlibrary/issues/12079) | Unify series search algorithm | P3 |
| [#11586](https://github.com/internetarchive/openlibrary/issues/11586) | Remove legacy IA-related Solr fields (`lending_edition_s`, `lending_identifier_s`, `printdisabled_s`) | P4 |
| [#11651](https://github.com/internetarchive/openlibrary/issues/11651) | Integration tests for Solr | P2 |

## PR Review Expectations

Any PR that touches Solr should address these before merging:

**Schema changes (`managed-schema.xml`)**
- [ ] New field has a clear purpose; not derivable from existing fields at query time
- [ ] Field type is appropriate: `string` for facets/filters, `text_en_splitting` for English full-text, `text_international` for author names, `pint`/`pfloat` for numerics
- [ ] `multiValued` is explicit and correct
- [ ] If `stored=false`: documented why (facet-only fields typically don't need stored values)
- [ ] `indexed=false, stored=false` for sort-only function fields (like trending)
- [ ] A full reindex will be required — noted in the PR description
- [ ] `solr_next` flag used if rolling out before reindex is complete

**Updater changes (`openlibrary/solr/updater/`)**
- [ ] New data fetched via `data_provider` — not direct DB calls inside the updater
- [ ] Handles missing/null values gracefully (many OL records are incomplete)
- [ ] Orphaned edition path still works (fake work key `/works/OL123M`)
- [ ] Order of updaters in `update.py` is preserved unless there's a documented reason to change it
- [ ] `author.py` updater: any changes to what's fetched from Solr use the JSON facet API correctly

**Search/query changes (`worksearch/`)**
- [ ] `AVAILABILITY_TO_PARAMS` in `code.py` kept in sync with `constants.js` in the JS frontend
- [ ] New facet fields added to `facet_fields` in the appropriate `SearchScheme`
- [ ] `facet_rewrites` updated if new filter values are added
- [ ] `field_name_map` updated if new field aliases are needed

**Any Solr PR**
- [ ] Tested locally with a running Solr instance (not just unit tests)
- [ ] `docker compose run --rm home make reindex-solr` completes without errors
- [ ] `curl "http://localhost:8983/solr/openlibrary/select?q=frankenstein&rows=3"` returns expected results
- [ ] If new fields added: `--update pprint /works/OL45883W` output shows the new field populated

## Pending Schema Changes (Open PRs)

These PRs add new Solr fields and have schema-first deployment requirements. Reviewed June 2026 by Saul.

---

### PR #12689 — Near-Realtime Loan Availability (`ebook_availability`, `ebook_becomes_available`, `loan_uid`)

**Branch:** `7450/loan-availability-updater`  
**Status:** Open, P2, ~32 days stale. No `Needs: Special Deploy` label — this is **a gap** (see below).

**Schema additions in `managed-schema.xml`:**

```xml
<field name="ebook_availability" type="string" multiValued="false" docValues="true"/>
<field name="ebook_becomes_available" type="pdate" multiValued="false"/>
<field name="loan_uid" type="plong" multiValued="false" docValues="true"/>
```

**Analysis:**

1. `ebook_availability` (`string`, `docValues=true`):
   - Valid values from `loan_availability_updater.py`: `"available"` / `"unavailable"`
   - Naming caution: this sits next to `ebook_access` (the enum `ebookAccessLevel`) and `ebook_provider`. The trio (`ebook_access`, `ebook_availability`, `ebook_provider`) is potentially confusing for API consumers. `ebook_access` answers "what's the highest-tier access level?" (static, updated on work reindex). `ebook_availability` answers "is it borrowable right now?" (near-realtime, updated by the standalone updater). These are complementary but distinct semantics.
   - Using `string` (not the `ebookAccessLevel` enum) means the schema doesn't enforce value constraints. Since this field has only two runtime values (`"available"` / `"unavailable"`), the loose type is acceptable but worth noting in the PR.
   - `docValues=true` explicit — correct for a field used in filter queries.

2. `ebook_becomes_available` (`pdate`):
   - Populated only when a borrowed copy's loan returns. The standalone updater queries `ebook_becomes_available:[* TO NOW]` to catch missed return events. This requires `indexed=true` (the default for point types — fine).
   - Missing `docValues="true"`. For `pdate`, docValues are NOT on by default at the field level (unlike numeric types). Without docValues you cannot sort on this field or use it in function queries. The current code only uses it as a range filter (`[* TO NOW]`), which only needs indexing — so functionally OK today. But if anyone later adds `sort=ebook_becomes_available asc`, they'll get a Solr error. Recommend adding `docValues="true"`.

3. `loan_uid` (`plong`, `docValues=true`):
   - Used as a cursor / watermark for `loan_availability_updater.py`: query `loan_uid:[* TO *]` sorted `loan_uid desc` to find the highest processed UID, enabling resume-from-last.
   - Operational metadata stored on the work document — an unusual design pattern (the work record becomes its own updater checkpoint). Pragmatic: avoids an external state store. But it means every work document that has ever been borrowed carries this field permanently. Not harmful for search; just unusual.
   - `docValues=true` is required for `sort=loan_uid desc` to work — correctly declared.

**Deployment ordering:**

> **⚠️ Missing `Needs: Special Deploy` label.** This PR has the same deployment risk as #12916: schemaless mode (`update.autoCreateFields=true`) is ON. If the app code deploys before the schema is updated, Solr auto-creates `ebook_availability` as `text_general` (analyzed/tokenized) instead of `string` (exact match). This would silently break all `ebook_availability:available` filter queries. The label should be added.

Correct deploy sequence:
1. Apply the three new field declarations to production Solr schema
2. Deploy the app code (adds fields during normal work updates)
3. Run `loan_availability_updater.py` (standalone, can be run after app is deployed)

---

### PR #12916 — Cover Dimensions in Solr (`cover_i`, `cover_width`, `cover_height`)

**Branch:** `feature/cover-size-in-solr`  
**Status:** Open. Labeled `Needs: Special Deploy` ✅. Dependency #12915 already merged ✅.

**Schema additions in `managed-schema.xml`:**

```xml
<field name="cover_i" type="pint" />
<field name="cover_width" type="pint" />
<field name="cover_height" type="pint" />
```

**Analysis:**

1. `cover_i` (`pint`): This field previously matched the `*_i` dynamic field rule and was already being indexed. Making it an explicit static field is correct — explicit declarations take precedence over dynamic fields and allow setting specific properties. Safe to add.

2. `cover_width` / `cover_height` (`pint`): Genuinely new fields. Values come from `SELECT width, height FROM cover WHERE id=$cover_id` against the covers DB. Both `EditionSolrBuilder` and `WorkSolrBuilder` are updated.

3. All three fields are missing `multiValued="false"`. A work or edition has one primary cover, so this should be explicit. The default is `multiValued="false"` in most Solr configurations, so it works, but explicit is better per the PR review checklist.

4. For `pint` fields, docValues are enabled by default via the field type definition — no explicit `docValues="true"` is needed. Sort and function queries will work.

**Deployment ordering:**

The `Needs: Special Deploy` label is correctly applied. Without it, if the code deploys before the schema update, schemaless mode would auto-create `cover_width` and `cover_height` as `text_general` (storing pixel integers as tokenized text — wrong type, queryable as numbers would break). Schema must go to production Solr first.

Correct deploy sequence:
1. Apply the three field declarations to production Solr schema
2. Deploy app code (#12916)

The dependency on #12915 (dead code cleanup) is satisfied — #12915 merged.

---

### PRs #12852 and #12846 — TBP Prices/Acquisition Feed

**Status:** Open. Related issue #12993 (affiliate server broken) blocks the full flow.

**Solr schema impact: none.** Neither PR touches `managed-schema.xml`. Both add:
- `openlibrary/core/schema.sql` — PostgreSQL table `tbp_feed_registry`
- `openlibrary/core/tbp.py` — Python class for feed ingestion
- Tests

The prices/acquisition data lands in the OL PostgreSQL DB (via TBP feed). The path from DB to Solr is future work — field names TBD. These PRs have no Solr deployment ordering constraint.

---

### Conflict Analysis

No field name conflicts among the three PR sets. All three add distinct fields:
- #12689: `ebook_availability`, `ebook_becomes_available`, `loan_uid`
- #12916: `cover_i`, `cover_width`, `cover_height`
- #12852/#12846: no Solr fields

Both #12689 and #12916 modify `managed-schema.xml`. They can be applied to the production schema in a single operation (one Solr schema update with all six fields), or sequentially in any order.

**Recommended deploy sequence (all three):**

| Step | Action |
|------|--------|
| 1 | Apply #12689 + #12916 schema fields to production Solr (can do both at once) |
| 2 | Deploy #12916 code (cover dimensions) |
| 3 | Deploy #12689 code (loan availability updater + core changes) |
| 4 | Run `loan_availability_updater.py` as a one-time backfill |
| 5 | #12852 / #12846 — independent; no Solr ordering concern |

## For New Contributors

1. Read the [OL dev setup](../ai-coding-guide.md) first — Docker is required
2. Start with `conf/solr/conf/managed-schema.xml` to understand what fields exist and why
3. Read `openlibrary/solr/updater/work.py` — it's the most complex piece; understanding `WorkSolrBuilder` unlocks everything
4. Read `openlibrary/plugins/worksearch/schemes/works.py` — this is the bridge between user queries and Solr parameters
5. The `ebook_access` enum and `AVAILABILITY_TO_PARAMS` are a frequent source of bugs — understand both before touching availability filters
6. Public docs: [docs.openlibrary.org/advanced/solr.html](https://docs.openlibrary.org/advanced/solr.html)
7. For OPDS/batch search integration, see [the OPDS system docs](../opds/README.md)
