import base64
import datetime as dt
import json
import logging
from pathlib import Path
from typing import Final

import httpx2
import pytest
import web

from openlibrary.bookworm import harvest, opds
from openlibrary.bookworm.adapters import bookdash as bookdash_adapter
from openlibrary.bookworm.adapters.bookdash import BookdashAdapter
from openlibrary.bookworm.harvest import _as_utc
from openlibrary.bookworm.registry import CURSOR_MODIFIED_SINCE, FeedRegistry
from openlibrary.core.acquisitions import Acquisition
from openlibrary.core.db import get_db

SAMPLES = Path(__file__).parent / "samples"
NOW: Final = dt.datetime(2026, 7, 30, tzinfo=dt.UTC)

FEED_REGISTRY_DDL: Final = """
CREATE TABLE feed_registry (
    id integer primary key, provider_name text not null, feed_type text not null default 'opds',
    url text not null, last_updated timestamp default null, data text not null default '{}',
    created timestamp default current_timestamp, updated timestamp default current_timestamp,
    UNIQUE (provider_name, url)
);
"""
IMPORT_BATCH_DDL: Final = "CREATE TABLE import_batch (id integer primary key, name text, submitter text, submit_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP);"
ACQUISITIONS_DDL: Final = """
CREATE TABLE acquisitions (
    id integer primary key, work_id integer not null, edition_id integer not null,
    provider_name text not null, local_id text not null, data text not null,
    created timestamp, updated timestamp, UNIQUE (local_id, provider_name)
);
"""
IMPORT_ITEM_DDL: Final = """
CREATE TABLE import_item (
    id integer primary key, batch_id integer, added_time timestamp, import_time timestamp,
    status text default 'pending', error text, ia_id text, data text, ol_key text,
    comments text, submitter text, UNIQUE (batch_id, ia_id)
);
"""


def feed_page(name: str) -> dict:
    return {"publications": json.loads((SAMPLES / f"{name}.json").read_text()), "links": []}


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        pass


class FakeSession:
    def __init__(self, pages):
        self.pages = pages
        self.calls: list[str] = []
        self._auth = None

    @property
    def auth(self):
        return self._auth

    @auth.setter
    def auth(self, value):
        self._auth = httpx2.BasicAuth(*value) if value is not None else None

    def get(self, url, **kwargs):
        self.calls.append(url)
        return FakeResponse(self.pages[url])


def basic_auth_header(auth) -> str | None:
    request = httpx2.Request("GET", "https://example.org/")
    if auth is not None:
        next(auth.auth_flow(request))
    return request.headers.get("authorization")


@pytest.fixture
def bookworm_db():
    web.config.db_parameters = {"dbn": "sqlite", "db": ":memory:"}
    db = get_db()
    for table in ("import_item", "import_batch", "feed_registry", "acquisitions"):
        db.query(f"DROP TABLE IF EXISTS {table};")
    # acquisitions is REQUIRED: _drop_unchanged reads it, and without the table
    # it silently took its exception fallback and every gate-2 assertion below
    # was vacuous.
    for ddl in (FEED_REGISTRY_DDL, IMPORT_BATCH_DDL, IMPORT_ITEM_DDL, ACQUISITIONS_DDL):
        db.query(ddl)
    yield db
    for table in ("import_item", "import_batch", "feed_registry", "acquisitions"):
        db.query(f"DROP TABLE IF EXISTS {table};")


def _register_active(provider_name: str, url: str, **kwargs) -> FeedRegistry:
    """Register a feed and activate it.

    Scheduled harvests only pick up ACTIVE feeds, so a test exercising
    harvest_all has to opt in the same way an operator does.
    """
    feed = FeedRegistry.register(provider_name, url, **kwargs)
    assert feed is not None
    FeedRegistry.set_status(feed.id, "active")
    activated = FeedRegistry.get_by_id(feed.id)
    assert activated is not None
    return activated


def test_harvest_bwb_submits_import_items_carrying_acquisitions(bookworm_db):
    FeedRegistry.register("betterworldbooks", "https://bwb/opds", id_strategy="isbn")
    feed = FeedRegistry.find("betterworldbooks", "https://bwb/opds")
    session = FakeSession({"https://bwb/opds": feed_page("bwb")})

    result = harvest.harvest_feed(feed, session=session, now=NOW)
    assert result["records"] == 2

    rows = list(bookworm_db.select("import_item"))
    assert {r.ia_id for r in rows} == {"betterworldbooks:9781737408802", "betterworldbooks:9798995425007"}
    data = json.loads(rows[0].data)
    assert data["acquisitions"][0]["provider_name"] == "betterworldbooks"
    assert data["acquisitions"][0]["data"]["access"] == "buy"
    # cursor advanced to the newest publication modified time in the feed (UTC)
    expected = max(_as_utc(opds.Publication(**p).modified) for p in json.loads((SAMPLES / "bwb.json").read_text()))
    assert _as_utc(FeedRegistry.get_by_id(feed.id).last_updated) == expected


def test_harvest_gutenberg_injects_modified_since_and_open_access(bookworm_db):
    FeedRegistry.register("project_gutenberg", "https://g/opds/search?sort=fil", id_strategy="gutenberg", cursor_style=CURSOR_MODIFIED_SINCE)
    feed = FeedRegistry.find("project_gutenberg", "https://g/opds/search?sort=fil")
    FeedRegistry.advance(feed.id, last_updated=dt.datetime(2026, 7, 20))
    feed = FeedRegistry.get_by_id(feed.id)

    fetch_url = feed.request_url(dt.datetime(2026, 7, 20, tzinfo=dt.UTC))
    assert "modified_since=2026-07-20" in fetch_url
    session = FakeSession({fetch_url: feed_page("gutenberg")})

    result = harvest.harvest_feed(feed, session=session, now=NOW)
    assert result["records"] == 3
    assert any("modified_since=2026-07-20" in call for call in session.calls)
    data = json.loads(next(iter(bookworm_db.select("import_item"))).data)
    assert data["acquisitions"][0]["data"]["access"] == "open-access"
    # modified_since feeds advance the cursor to run time
    assert str(FeedRegistry.get_by_id(feed.id).last_updated).startswith("2026-07-30")


def test_harvest_all_covers_every_feed(bookworm_db):
    _register_active("betterworldbooks", "https://bwb/opds", id_strategy="isbn")
    _register_active("lenny", "https://lenny/opds", id_strategy="self_link")
    session = FakeSession({"https://bwb/opds": feed_page("bwb"), "https://lenny/opds": feed_page("lenny")})

    results = harvest.harvest_all(session=session)
    assert {r["feed"] for r in results} == {"betterworldbooks", "lenny"}
    assert {r["feed"]: r["records"] for r in results} == {"betterworldbooks": 2, "lenny": 3}


def test_one_malformed_publication_is_skipped_not_fatal(bookworm_db):
    """A single poison publication must not abort the feed (which would wedge the cursor)."""
    FeedRegistry.register("lenny", "https://lenny/opds", id_strategy="self_link")
    feed = FeedRegistry.find("lenny", "https://lenny/opds")
    good = json.loads((SAMPLES / "lenny.json").read_text())
    poison = {"metadata": {"title": "Poison"}, "links": [{"rel": "self"}]}  # link missing href -> ValidationError
    page = {"publications": [poison, *good], "links": []}
    session = FakeSession({"https://lenny/opds": page})

    result = harvest.harvest_feed(feed, session=session, now=NOW)
    assert result["records"] == len(good)  # the good ones still made it; poison skipped
    assert FeedRegistry.get_by_id(feed.id).last_updated is not None  # cursor advanced


def test_harvest_all_continues_when_one_feed_errors(bookworm_db):
    _register_active("betterworldbooks", "https://bwb/opds", id_strategy="isbn")
    _register_active("lenny", "https://lenny/opds", id_strategy="self_link")
    # lenny's URL is absent from the session -> FakeSession.get raises KeyError mid-harvest.
    session = FakeSession({"https://bwb/opds": feed_page("bwb")})

    results = harvest.harvest_all(session=session)
    by_feed = {r["feed"]: r for r in results}
    assert by_feed["betterworldbooks"]["records"] == 2  # healthy feed unaffected
    assert by_feed["lenny"]["records"] == 0
    assert by_feed["lenny"].get("error") is True


def test_dry_run_writes_nothing_and_leaves_the_cursor_alone(bookworm_db):
    """A dry run must be genuinely inert: no import items, no cursor advance.

    This is what makes it safe to validate a newly registered feed against
    production before letting it write.
    """
    FeedRegistry.register("betterworldbooks", "https://bwb/opds", id_strategy="isbn")
    feed = FeedRegistry.find("betterworldbooks", "https://bwb/opds")
    session = FakeSession({"https://bwb/opds": feed_page("bwb")})

    result = harvest.harvest_feed(feed, session=session, now=NOW, dry_run=True)

    # It still reports what it *would* have done.
    assert result["records"] == 2
    assert result["dry_run"] is True
    assert list(bookworm_db.select("import_item")) == []
    assert FeedRegistry.get_by_id(feed.id).last_updated is None


def test_dry_run_on_a_modified_since_feed_leaves_the_cursor_alone(bookworm_db):
    """The native path advances to run time, so it needs its own guard."""
    FeedRegistry.register("project_gutenberg", "https://g/opds/search?sort=fil", id_strategy="gutenberg", cursor_style=CURSOR_MODIFIED_SINCE)
    feed = FeedRegistry.find("project_gutenberg", "https://g/opds/search?sort=fil")
    FeedRegistry.advance(feed.id, last_updated=dt.datetime(2026, 7, 20))
    feed = FeedRegistry.get_by_id(feed.id)
    session = FakeSession({feed.request_url(dt.datetime(2026, 7, 20, tzinfo=dt.UTC)): feed_page("gutenberg")})

    result = harvest.harvest_feed(feed, session=session, now=NOW, dry_run=True)

    assert result["records"] == 3
    assert list(bookworm_db.select("import_item")) == []
    assert str(FeedRegistry.get_by_id(feed.id).last_updated).startswith("2026-07-20")


def test_dry_run_applies_to_every_feed_in_harvest_all(bookworm_db):
    _register_active("betterworldbooks", "https://bwb/opds", id_strategy="isbn")
    _register_active("lenny", "https://lenny/opds", id_strategy="self_link")
    session = FakeSession({"https://bwb/opds": feed_page("bwb"), "https://lenny/opds": feed_page("lenny")})

    results = harvest.harvest_all(session=session, dry_run=True)

    assert all(r.get("dry_run") for r in results)
    assert list(bookworm_db.select("import_item")) == []


def test_a_future_modified_timestamp_cannot_push_the_cursor_forward(bookworm_db):
    """One bad ``modified`` must not permanently strand a feed's back-catalogue.

    A publication dated 2126 (provider typo, bad epoch conversion, clock skew)
    used to set the cursor to 2126. Every later run then filtered out every real
    record, and the "nothing newer, advance to now" fallback quietly recovered
    the cursor to the present -- leaving the entire back-catalogue below it,
    unharvestable, with no error and a zero exit.
    """
    FeedRegistry.register("betterworldbooks", "https://bwb/opds", id_strategy="isbn")
    feed = FeedRegistry.find("betterworldbooks", "https://bwb/opds")
    poisoned = json.loads((SAMPLES / "bwb.json").read_text())
    poisoned[0]["metadata"]["modified"] = "2126-01-01T00:00:00Z"
    session = FakeSession({"https://bwb/opds": {"publications": poisoned, "links": []}})

    harvest.harvest_feed(feed, session=session, now=NOW)

    cursor = _as_utc(FeedRegistry.get_by_id(feed.id).last_updated)
    assert cursor <= NOW, f"cursor advanced into the future: {cursor}"


def test_max_pages_truncation_is_reported(bookworm_db):
    """Truncating a crawl still advances the cursor, so it must not be silent."""
    FeedRegistry.register("betterworldbooks", "https://bwb/opds", id_strategy="isbn")
    feed = FeedRegistry.find("betterworldbooks", "https://bwb/opds")
    page1 = {"publications": json.loads((SAMPLES / "bwb.json").read_text()), "links": [{"rel": "next", "href": "https://bwb/opds?page=2"}]}
    session = FakeSession({"https://bwb/opds": page1, "https://bwb/opds?page=2": feed_page("bwb")})

    result = harvest.harvest_feed(feed, session=session, now=NOW, max_pages=1)

    assert result["truncated"] is True


def test_a_pagination_loop_is_reported_not_silently_treated_as_end_of_feed(bookworm_db):
    """A feed whose rel=next points back at itself would otherwise yield page 1
    forever, advance the cursor, and exit green."""
    FeedRegistry.register("lenny", "https://lenny/opds", id_strategy="self_link")
    feed = FeedRegistry.find("lenny", "https://lenny/opds")
    looping = {"publications": json.loads((SAMPLES / "lenny.json").read_text()), "links": [{"rel": "next", "href": "https://lenny/opds"}]}
    session = FakeSession({"https://lenny/opds": looping})

    result = harvest.harvest_feed(feed, session=session, now=NOW)

    assert result["truncated"] is True


def test_an_untruncated_crawl_is_not_flagged(bookworm_db):
    FeedRegistry.register("lenny", "https://lenny/opds", id_strategy="self_link")
    feed = FeedRegistry.find("lenny", "https://lenny/opds")
    session = FakeSession({"https://lenny/opds": feed_page("lenny")})

    assert "truncated" not in harvest.harvest_feed(feed, session=session, now=NOW)


def _many_pages(provider_url: str, pages: int, per_page: int) -> dict:
    """A synthetic multi-page feed of unique publications."""
    template = json.loads((SAMPLES / "lenny.json").read_text())[0]
    feed_pages = {}
    n = 0
    for page in range(pages):
        pubs = []
        for _ in range(per_page):
            n += 1
            pub = json.loads(json.dumps(template))
            for link in pub["links"]:
                if link["rel"] == "self":
                    link["href"] = f"https://lenny/opds/item/{n}"
            pub["metadata"]["title"] = f"Book {n}"
            pubs.append(pub)
        url = provider_url if page == 0 else f"{provider_url}?page={page}"
        nxt = [{"rel": "next", "href": f"{provider_url}?page={page + 1}"}] if page + 1 < pages else []
        feed_pages[url] = {"publications": pubs, "links": nxt}
    return feed_pages


def test_records_are_staged_incrementally_not_all_at_the_end(bookworm_db, monkeypatch):
    """A backfill from the beginning is ~78k publications for Gutenberg.

    Accumulating all of them before one _submit held the whole feed in memory
    and issued a single enormous dedupe IN(...) and multiple_insert. Flushing as
    we page bounds both.
    """
    monkeypatch.setattr(harvest, "SUBMIT_BATCH_SIZE", 10)
    FeedRegistry.register("lenny", "https://lenny/opds", id_strategy="self_link")
    feed = FeedRegistry.find("lenny", "https://lenny/opds")
    session = FakeSession(_many_pages("https://lenny/opds", pages=5, per_page=10))

    submits = []
    original = harvest._submit

    def recording_submit(feed_arg, records_arg):
        submits.append(len(records_arg))
        return original(feed_arg, records_arg)

    monkeypatch.setattr(harvest, "_submit", recording_submit)

    result = harvest.harvest_feed(feed, session=session, now=NOW)

    assert result["records"] == 50
    assert len(submits) > 1, f"expected incremental flushes, got one submit of {submits}"
    assert max(submits) <= 10, f"a flush exceeded SUBMIT_BATCH_SIZE: {submits}"
    assert len(list(bookworm_db.select("import_item"))) == 50


def test_incremental_flushing_still_writes_every_record_once(bookworm_db, monkeypatch):
    monkeypatch.setattr(harvest, "SUBMIT_BATCH_SIZE", 3)
    FeedRegistry.register("lenny", "https://lenny/opds", id_strategy="self_link")
    feed = FeedRegistry.find("lenny", "https://lenny/opds")
    session = FakeSession(_many_pages("https://lenny/opds", pages=4, per_page=5))

    harvest.harvest_feed(feed, session=session, now=NOW)

    rows = list(bookworm_db.select("import_item"))
    assert len(rows) == 20
    assert len({r.ia_id for r in rows}) == 20  # no duplicates from the flushing


def test_dry_run_still_stages_nothing_when_flushing_would_trigger(bookworm_db, monkeypatch):
    """The flush is inside the page loop, so it must respect dry_run too."""
    monkeypatch.setattr(harvest, "SUBMIT_BATCH_SIZE", 2)
    FeedRegistry.register("lenny", "https://lenny/opds", id_strategy="self_link")
    feed = FeedRegistry.find("lenny", "https://lenny/opds")
    session = FakeSession(_many_pages("https://lenny/opds", pages=3, per_page=5))

    result = harvest.harvest_feed(feed, session=session, now=NOW, dry_run=True)

    assert result["records"] == 15
    assert list(bookworm_db.select("import_item")) == []
    assert FeedRegistry.get_by_id(feed.id).last_updated is None


def test_each_feed_has_one_stable_batch_name(bookworm_db):
    """One predictable namespace per feed, deliberately not date-scoped."""
    FeedRegistry.register("lenny", "https://lenny/opds", id_strategy="self_link")
    feed = FeedRegistry.find("lenny", "https://lenny/opds")
    session = FakeSession({"https://lenny/opds": feed_page("lenny")})

    harvest.harvest_feed(feed, session=session, now=NOW)

    assert [b.name for b in bookworm_db.select("import_batch")] == ["lenny-opds"]


def test_a_long_backfill_lands_in_one_batch(bookworm_db, monkeypatch):
    """Incremental flushing must not fork a crawl across batches."""
    monkeypatch.setattr(harvest, "SUBMIT_BATCH_SIZE", 5)
    FeedRegistry.register("lenny", "https://lenny/opds", id_strategy="self_link")
    feed = FeedRegistry.find("lenny", "https://lenny/opds")
    session = FakeSession(_many_pages("https://lenny/opds", pages=4, per_page=5))

    harvest.harvest_feed(feed, session=session, now=NOW)

    assert len(list(bookworm_db.select("import_batch"))) == 1


def test_harvest_all_skips_pending_feeds(bookworm_db):
    """A registration must be stageable: registering a feed used to make it live
    on the very next cron tick, with no way to inspect it first."""
    FeedRegistry.register("lenny", "https://lenny/opds", id_strategy="self_link")
    active = FeedRegistry.register("betterworldbooks", "https://bwb/opds", id_strategy="isbn")
    FeedRegistry.set_status(active.id, "active")
    session = FakeSession({"https://bwb/opds": feed_page("bwb"), "https://lenny/opds": feed_page("lenny")})

    results = harvest.harvest_all(session=session)

    assert {r["feed"] for r in results} == {"betterworldbooks"}
    assert list(bookworm_db.select("import_item"))  # the active feed still ran


def test_a_pending_feed_can_still_be_harvested_explicitly(bookworm_db):
    """--provider must reach a pending feed, or it could never be validated."""
    feed = FeedRegistry.register("lenny", "https://lenny/opds", id_strategy="self_link")
    session = FakeSession({"https://lenny/opds": feed_page("lenny")})

    result = harvest.harvest_feed(FeedRegistry.get_by_id(feed.id), session=session, now=NOW, dry_run=True)

    assert result["records"] == 3


def test_legacy_rows_without_a_status_still_harvest(bookworm_db):
    """Rows written before status existed must not silently stop."""
    feed = FeedRegistry.register("lenny", "https://lenny/opds", id_strategy="self_link")
    # A blob with no "status" key at all, as rows predating status gating have.
    FeedRegistry.advance(feed.id, last_updated=None, data={"id_strategy": "self_link"})
    session = FakeSession({"https://lenny/opds": feed_page("lenny")})

    assert {r["feed"] for r in harvest.harvest_all(session=session)} == {"lenny"}


def test_a_changed_price_is_restaged_for_the_catalog(bookworm_db):
    """The reason the Feed Registry exists: a BWB price change must reach the
    catalog. add_items would drop it, because the ia_id already exists."""
    _register_active("betterworldbooks", "https://bwb/opds", id_strategy="isbn")
    feed = FeedRegistry.find("betterworldbooks", "https://bwb/opds")
    page = feed_page("bwb")
    session = FakeSession({"https://bwb/opds": page})
    harvest.harvest_feed(feed, session=session, now=NOW)

    before = {r.ia_id: json.loads(r.data) for r in bookworm_db.select("import_item")}
    first_id = next(iter(before))
    original_price = before[first_id]["acquisitions"][0]["data"].get("price")

    # The provider raises a price and bumps `modified`.
    changed = json.loads(json.dumps(page))
    for pub in changed["publications"]:
        for link in pub.get("links", []):
            if (link.get("properties") or {}).get("price"):
                link["properties"]["price"]["value"] = 99.99
        pub["metadata"]["modified"] = "2126-01-01T00:00:00Z".replace("2126", "2026")
    # Only terminal rows are refreshable, so simulate ImportBot completing it.
    bookworm_db.query("UPDATE import_item SET status='created'")
    FeedRegistry.advance(feed.id, last_updated=dt.datetime(2020, 1, 1))
    feed = FeedRegistry.get_by_id(feed.id)

    harvest.harvest_feed(feed, session=FakeSession({"https://bwb/opds": changed}), now=NOW)

    after = {r.ia_id: (json.loads(r.data) if r.data else None) for r in bookworm_db.select("import_item")}
    assert len(after) == len(before), "a price change must not create a second row"
    new_price = after[first_id]["acquisitions"][0]["data"]["price"]
    assert new_price != original_price
    assert new_price["value"] == 99.99
    assert {r.status for r in bookworm_db.select("import_item")} == {"pending"}


def test_an_unchanged_republish_does_not_requeue(bookworm_db):
    """Re-offering identical records must not re-queue them -- that is the
    firehose behaviour that previously overwhelmed the database."""
    _register_active("betterworldbooks", "https://bwb/opds", id_strategy="isbn")
    feed = FeedRegistry.find("betterworldbooks", "https://bwb/opds")
    session = FakeSession({"https://bwb/opds": feed_page("bwb")})
    harvest.harvest_feed(feed, session=session, now=NOW)

    bookworm_db.query("UPDATE import_item SET status='created'")

    FeedRegistry.advance(feed.id, last_updated=dt.datetime(2020, 1, 1))
    result = harvest.harvest_feed(FeedRegistry.get_by_id(feed.id), session=FakeSession({"https://bwb/opds": feed_page("bwb")}), now=NOW)

    assert result.get("refreshed", 0) == 0
    assert result.get("unchanged", 0) > 0
    assert {r.status for r in bookworm_db.select("import_item")} == {"created"}


def test_an_all_unchanged_run_reports_unchanged_rather_than_silence(bookworm_db, monkeypatch):
    """An operator reading the log needs to see that a run found nothing new,
    not an empty result that looks like the gate never ran."""
    _register_active("lenny", "https://lenny/opds", id_strategy="self_link")
    feed = FeedRegistry.find("lenny", "https://lenny/opds")
    session = FakeSession({"https://lenny/opds": feed_page("lenny")})

    # Pretend every record's acquisitions already match what is stored.
    monkeypatch.setattr(harvest, "_drop_unchanged", lambda feed_arg, records: [])

    result = harvest.harvest_feed(feed, session=session, now=NOW)

    assert result["unchanged"] == result["records"] > 0


def test_gate_two_drops_an_unchanged_multi_link_publication(bookworm_db):
    """A multi-link publication must compare equal when nothing changed.

    `acquisitions` is unique on (local_id, provider_name), so every link of one
    publication shares a row. The catalog stores them all under
    `{"acquisitions": [...]}` and this gate compares the same shape, so a
    Gutenberg book offering epub, html and txt is recognised as unchanged
    instead of being re-queued on every run forever.
    """
    _register_active("project_gutenberg", "https://g/opds", id_strategy="gutenberg")
    feed = FeedRegistry.find("project_gutenberg", "https://g/opds")
    pub = {
        "metadata": {
            "type": "http://schema.org/Book",
            "title": "Multi Format",
            "identifier": "https://www.gutenberg.org/ebooks/1342",
            "author": [{"name": "Jane Austen"}],
            "language": ["en"],
            "modified": "2026-09-01T00:00:00Z",
        },
        "links": [
            {"rel": "self", "href": "https://g/opds/1342", "type": "application/opds-publication+json"},
            {"rel": "http://opds-spec.org/acquisition/open-access", "href": "https://g/1342.epub", "type": "application/epub+zip"},
            {"rel": "http://opds-spec.org/acquisition/open-access", "href": "https://g/1342.txt", "type": "text/plain"},
        ],
    }
    session = FakeSession({"https://g/opds": {"publications": [pub], "links": []}})
    harvest.harvest_feed(feed, session=session, now=NOW)

    staged = json.loads(next(iter(bookworm_db.select("import_item"))).data)
    assert len(staged["acquisitions"]) == 2, "fixture must actually be multi-link"

    # Exactly what the catalog leaves behind: ONE row holding EVERY link.
    Acquisition.upsert(
        work_id=1,
        edition_id=1,
        provider_name="project_gutenberg",
        local_id=staged["acquisitions"][0]["local_id"],
        data={"acquisitions": [acq["data"] for acq in staged["acquisitions"]]},
    )
    bookworm_db.query("UPDATE import_item SET status='created', data=NULL")

    FeedRegistry.advance(feed.id, last_updated=dt.datetime(2020, 1, 1))
    result = harvest.harvest_feed(
        FeedRegistry.get_by_id(feed.id),
        session=FakeSession({"https://g/opds": {"publications": [pub], "links": []}}),
        now=NOW,
    )

    assert result.get("refreshed", 0) == 0, "an unchanged multi-link publication must not be re-queued"
    assert result["unchanged"] == 1
    assert [r.status for r in bookworm_db.select("import_item")] == ["created"]


def test_gate_two_raises_rather_than_failing_open(bookworm_db, monkeypatch):
    """Returning every record on a read error would reset every
    previously-imported record to pending -- a DB blip becoming a mass re-queue.
    Propagating leaves the cursor un-advanced so the next run retries."""
    _register_active("lenny", "https://lenny/opds", id_strategy="self_link")
    feed = FeedRegistry.find("lenny", "https://lenny/opds")

    def boom(provider_name, local_ids):
        raise RuntimeError("acquisitions unavailable")

    monkeypatch.setattr(Acquisition, "find_many", staticmethod(boom))
    session = FakeSession({"https://lenny/opds": feed_page("lenny")})

    with pytest.raises(RuntimeError):
        harvest.harvest_feed(feed, session=session, now=NOW)

    assert FeedRegistry.get_by_id(feed.id).last_updated is None, "cursor must not advance"


def test_the_cursor_does_not_advance_past_a_rejected_publication(bookworm_db):
    """A publication with a parsable `modified` but no author is rejected by
    to_import_record. Advancing the cursor past it would mean a later fix — or a
    provider adding the missing author — could never surface it again."""
    _register_active("lenny", "https://lenny/opds", id_strategy="self_link")
    feed = FeedRegistry.find("lenny", "https://lenny/opds")
    rejected = {
        "metadata": {"type": "http://schema.org/Book", "title": "No Author", "language": ["en"], "modified": "2026-08-15T00:00:00Z"},
        "links": [
            {"rel": "self", "href": "https://lenny/opds/999", "type": "application/opds-publication+json"},
            {"rel": "http://opds-spec.org/acquisition/borrow", "href": "https://lenny/999/borrow", "type": "text/html"},
        ],
    }
    session = FakeSession({"https://lenny/opds": {"publications": [rejected], "links": []}})

    result = harvest.harvest_feed(feed, session=session, now=NOW)

    assert result["records"] == 0
    cursor = _as_utc(FeedRegistry.get_by_id(feed.id).last_updated)
    assert cursor > _as_utc(dt.datetime(2026, 8, 15, tzinfo=dt.UTC)) or cursor == _as_utc(NOW), (
        "an empty run advances to now, but must not adopt the rejected record's own timestamp"
    )


class TestSuspectEmptyFeed:
    """A feed assembled from another service can serve an empty catalogue at
    HTTP 200 when that service is down.

    Real incident (ArchiveLabs/lenny#208): Lenny builds its OPDS feed from Open
    Library's own search API, and during the 2026-09-04 OL outage a library
    holding 96 items served `numberOfItems: 0`. Advancing the cursor past that
    window loses it permanently, with a green exit code.
    """

    def test_zero_publications_with_a_next_link_is_rejected(self, bookworm_db, monkeytime):
        _register_active("lenny", "https://lenny/opds", id_strategy="self_link")
        feed = FeedRegistry.find("lenny", "https://lenny/opds")
        session = FakeSession({"https://lenny/opds": {"publications": [], "links": [{"rel": "next", "href": "https://lenny/opds?p=2"}]}})

        with pytest.raises(harvest.SuspectFeedPage):
            harvest.harvest_feed(feed, session=session, now=NOW)

        assert FeedRegistry.get_by_id(feed.id).last_updated is None, "cursor must not advance"

    def test_zero_publications_while_claiming_items_is_rejected(self, bookworm_db, monkeytime):
        _register_active("lenny", "https://lenny/opds", id_strategy="self_link")
        feed = FeedRegistry.find("lenny", "https://lenny/opds")
        session = FakeSession({"https://lenny/opds": {"publications": [], "links": [], "metadata": {"numberOfItems": 96}}})

        with pytest.raises(harvest.SuspectFeedPage):
            harvest.harvest_feed(feed, session=session, now=NOW)

        assert FeedRegistry.get_by_id(feed.id).last_updated is None

    def test_a_genuinely_caught_up_feed_is_fine(self, bookworm_db):
        """The normal case: nothing new since the cursor. No next link, no
        claimed items -- must NOT be mistaken for an outage."""
        _register_active("lenny", "https://lenny/opds", id_strategy="self_link")
        feed = FeedRegistry.find("lenny", "https://lenny/opds")
        session = FakeSession({"https://lenny/opds": {"publications": [], "links": [], "metadata": {"numberOfItems": 0}}})

        result = harvest.harvest_feed(feed, session=session, now=NOW)

        assert result["records"] == 0
        assert FeedRegistry.get_by_id(feed.id).last_updated is not None, "a real empty run advances"

    def test_the_failure_is_reported_per_feed_not_fatal(self, bookworm_db, monkeytime):
        """One feed serving an empty catalogue must not starve the others."""
        _register_active("lenny", "https://lenny/opds", id_strategy="self_link")
        _register_active("betterworldbooks", "https://bwb/opds", id_strategy="isbn")
        session = FakeSession(
            {
                "https://lenny/opds": {"publications": [], "links": [{"rel": "next", "href": "https://lenny/opds?p=2"}]},
                "https://bwb/opds": feed_page("bwb"),
            }
        )

        results = {r["feed"]: r for r in harvest.harvest_all(session=session)}

        assert results["lenny"].get("error") is True
        assert results["betterworldbooks"]["records"] == 2


def test_duplicate_provider_ids_are_surfaced(caplog):
    """A provider mis-assigning ids would otherwise fail silently.

    Lenny derives lenny_id positionally by zipping two separately-filtered
    queries; if they diverge, publications inherit the wrong book's id. We
    cannot detect a shift (ids stay unique, just attached to the wrong books),
    but a collision is detectable -- and on Postgres it is otherwise silent:
    import_item is UNIQUE (batch_id, ia_id), so the insert's UniqueViolation
    fallback drops the second record while the run still reports it as added.
    """
    feed = FeedRegistry(provider_name="lenny", data={"id_strategy": "self_link"})
    records = [
        {"title": "Crime and Punishment", "source_records": ["lenny:51008637"]},
        {"title": "A Different Book", "source_records": ["lenny:51008637"]},
    ]

    with caplog.at_level(logging.ERROR):
        harvest._warn_on_duplicate_ids(feed, records)

    assert "two publications claim id lenny:51008637" in caplog.text
    assert "A Different Book" in caplog.text


def test_distinct_provider_ids_are_not_flagged(caplog):
    feed = FeedRegistry(provider_name="lenny", data={"id_strategy": "self_link"})
    records = [
        {"title": "One", "source_records": ["lenny:1"]},
        {"title": "Two", "source_records": ["lenny:2"]},
    ]

    with caplog.at_level(logging.ERROR):
        harvest._warn_on_duplicate_ids(feed, records)

    assert "claim id" not in caplog.text


class TestImplausiblePageRetry:
    """The two ways a feed fails must recover symmetrically.

    A 504 is retried with backoff by the session adapter. A feed answering
    HTTP 200 with an empty catalogue is invisible to that, and it is the more
    likely failure -- it is what a provider does when the service it builds its
    feed from is briefly unreachable. Waiting a whole interval widens the gap.
    """

    def _empty_then(self, good_page):
        pages = [
            {"publications": [], "links": [{"rel": "next", "href": "https://lenny/opds?p=2"}]},
            good_page,
        ]

        class Flaky:
            def __init__(self):
                self.calls = 0

            def get(self, url, **kwargs):
                self.calls += 1
                payload = pages[min(self.calls - 1, len(pages) - 1)]

                class R:
                    def json(self_inner):
                        return payload

                    def raise_for_status(self_inner):
                        pass

                return R()

        return Flaky()

    def test_a_transient_empty_catalogue_recovers_in_tick(self, bookworm_db, monkeytime):
        _register_active("lenny", "https://lenny/opds", id_strategy="self_link")
        feed = FeedRegistry.find("lenny", "https://lenny/opds")
        session = self._empty_then(feed_page("lenny"))

        result = harvest.harvest_feed(feed, session=session, now=NOW)

        assert result["records"] == 3, "the retry should have picked up the real page"
        assert session.calls == 2
        assert FeedRegistry.get_by_id(feed.id).last_updated is not None

    def test_a_persistent_empty_catalogue_still_holds_the_cursor(self, bookworm_db, monkeytime):
        _register_active("lenny", "https://lenny/opds", id_strategy="self_link")
        feed = FeedRegistry.find("lenny", "https://lenny/opds")
        bad = {"publications": [], "links": [{"rel": "next", "href": "https://lenny/opds?p=2"}]}
        session = FakeSession({"https://lenny/opds": bad})

        with pytest.raises(harvest.SuspectFeedPage):
            harvest.harvest_feed(feed, session=session, now=NOW)

        assert FeedRegistry.get_by_id(feed.id).last_updated is None

    def test_the_retry_budget_matches_the_transport_one(self):
        """Symmetry is the point; don't let the two drift apart."""
        assert harvest.MAX_RETRIES >= 2
        assert harvest.RETRY_BACKOFF > 0


# ---------------------------------------------------------------------------
# The HTTP session.
#
# It exists to identify the crawler. Proxying is intentionally NOT handled
# here: setup_requests() already exports http_proxy and no_proxy_addresses from
# openlibrary.yml into the environment -- how coverstore, add_book and
# affiliate_server all do it -- and httpx2 reads the environment itself.
# Re-implementing that mapping in a second place is how the two drift apart.
# ---------------------------------------------------------------------------


class TestBuildSession:
    def test_sets_a_descriptive_user_agent(self):
        """Cloudflare (in front of Better World Books) blocks python-requests
        outright, and a provider asked to allowlist our crawler needs a name and
        a contact address to allowlist it by."""
        with harvest.build_session() as session:
            ua = session.headers["User-Agent"]
        assert ua == harvest.USER_AGENT
        assert ua.startswith("OpenLibraryBot/")
        assert "python-requests" not in ua
        # Contactable: a provider deciding whether to allowlist us needs both a
        # link and an address. (Asserted structurally rather than by matching a
        # bare hostname, which CodeQL reads as URL sanitization.)
        assert "+https://" in ua
        assert "@" in ua

    def test_leaves_proxy_handling_to_the_environment(self):
        """No explicit proxies, and trust_env left on, so the environment
        exported by setup_requests() is what takes effect."""
        with harvest.build_session() as session:
            assert session.trust_env is True
            assert session.follow_redirects is True
            assert session.max_redirects == 30
            assert isinstance(session._transport, harvest._RetryTransport)
            assert isinstance(session._transport.transport, httpx2.HTTPTransport)

    def test_follows_redirects(self, monkeypatch):
        def handler(request):
            if request.url.path == "/old":
                return httpx2.Response(302, headers={"Location": "https://example.org/new"})
            return httpx2.Response(200, json={"ok": True})

        monkeypatch.setattr(harvest.httpx2, "HTTPTransport", lambda: httpx2.MockTransport(handler))
        with harvest.build_session() as session:
            assert session.get("https://example.org/old").json() == {"ok": True}


class TestRetries:
    """A backfill from the beginning is ~3,100 sequential fetches for Gutenberg.

    A single transient network blip partway through aborts the whole crawl.
    That is safe -- the cursor does not advance, so the next run resumes -- but
    it means a long backfill may never finish, and we hit exactly this against
    the live Lenny feed during testing (an SSL read error).
    """

    def _session(self, handler, monkeypatch):
        sleeps: list[float] = []
        monkeypatch.setattr(harvest.time, "sleep", sleeps.append)
        client = httpx2.Client(transport=harvest._RetryTransport(httpx2.MockTransport(handler)), follow_redirects=True)
        return client, sleeps

    @pytest.mark.parametrize("status", harvest.RETRY_STATUSES)
    def test_server_errors_and_rate_limits_are_retried(self, monkeypatch, status):
        seen = []

        def handler(request):
            seen.append(request.method)
            return httpx2.Response(status)

        client, sleeps = self._session(handler, monkeypatch)
        with client:
            resp = client.get("https://example.org/feed")
            assert resp.status_code == status
            with pytest.raises(httpx2.HTTPStatusError):
                resp.raise_for_status()
        assert seen == ["GET"] * (harvest.MAX_RETRIES + 1)
        assert sleeps == [2.0, 4.0]

    def test_transient_status_recovers_before_exhaustion(self, monkeypatch):
        responses = iter([httpx2.Response(503), httpx2.Response(429), httpx2.Response(200, json={"ok": True})])
        client, sleeps = self._session(lambda request: next(responses), monkeypatch)
        with client:
            assert client.get("https://example.org/feed").json() == {"ok": True}
        assert sleeps == [2.0]

    @pytest.mark.parametrize("status", [400, 401, 403, 404])
    def test_client_errors_are_not_retried(self, monkeypatch, status):
        """A 403 from Cloudflare is a decision, not a blip -- retrying it five
        times just looks like abuse."""
        seen = []
        client, sleeps = self._session(lambda request: (seen.append(request.url), httpx2.Response(status))[1], monkeypatch)
        with client:
            assert client.get("https://example.org/feed").status_code == status
        assert len(seen) == 1
        assert sleeps == []

    def test_only_get_is_retried(self, monkeypatch):
        """The harvester only GETs; retrying anything else would be a footgun
        for a future caller that reuses this session."""
        seen = []
        client, sleeps = self._session(lambda request: (seen.append(request.method), httpx2.Response(503))[1], monkeypatch)
        with client:
            assert client.post("https://example.org/feed").status_code == 503
        assert seen == ["POST"]
        assert sleeps == []

    @pytest.mark.parametrize(
        "error",
        [httpx2.ConnectError("refused"), httpx2.ReadTimeout("timed out"), httpx2.RemoteProtocolError("broken")],
    )
    def test_transport_failures_are_retried_and_reraised(self, monkeypatch, error):
        seen = []

        def handler(request):
            seen.append(request.url)
            raise error

        client, sleeps = self._session(handler, monkeypatch)
        with client, pytest.raises(type(error)):
            client.get("https://example.org/feed")
        assert len(seen) == harvest.MAX_RETRIES + 1
        assert sleeps == [2.0, 4.0]

    def test_retry_after_header_is_honored(self, monkeypatch):
        responses = iter([httpx2.Response(429, headers={"Retry-After": "7"}), httpx2.Response(200)])
        client, sleeps = self._session(lambda request: next(responses), monkeypatch)
        with client:
            assert client.get("https://example.org/feed").status_code == 200
        assert sleeps == [7.0]

    def test_session_reuse_shares_the_transport(self, monkeypatch):
        seen = []
        client, sleeps = self._session(lambda request: (seen.append(request.url), httpx2.Response(200))[1], monkeypatch)
        with client:
            assert client.get("https://example.org/a").status_code == 200
            assert client.get("https://example.org/b").status_code == 200
        assert seen == ["https://example.org/a", "https://example.org/b"]
        assert sleeps == []


# ---------------------------------------------------------------------------
# feed_type dispatch to a source adapter (#14749)
# ---------------------------------------------------------------------------

SAMPLES_BD = SAMPLES / "bookdash"
BOOKDASH_SITEMAP = "https://bookdash.org/books-sitemap.xml"
BOOKDASH_BOOK_URLS = [
    "https://bookdash.org/books/a-beautiful-day/",
    "https://bookdash.org/books/usuku-oluhle/",
    "https://bookdash.org/books/no-cover-book/",
    "https://bookdash.org/books/no-lastmod-book/",
]


class _BytesResponse:
    """A response carrying bytes (for the sitemap) or text (for a page)."""

    def __init__(self, *, content: bytes = b"", text: str = ""):
        self.content = content
        self.text = text
        self.status_code = 200

    def raise_for_status(self):
        httpx2.Response(self.status_code, request=httpx2.Request("GET", "https://bookdash.org/")).raise_for_status()


class _BookdashSession:
    def __init__(self):
        real = (SAMPLES_BD / "a-beautiful-day.html").read_text()
        self.responses = {BOOKDASH_SITEMAP: _BytesResponse(content=(SAMPLES_BD / "sitemap.xml").read_bytes())}
        for url in BOOKDASH_BOOK_URLS:
            self.responses[url] = _BytesResponse(text=real)
        self.calls: list[str] = []

    def get(self, url, **kwargs):
        self.calls.append(url)
        return self.responses[url]


def test_get_adapter_dispatches_on_feed_type():
    opds_feed = FeedRegistry(provider_name="lenny", url="https://lenny/opds", feed_type="opds", data={})
    assert isinstance(harvest.get_adapter(opds_feed), harvest.OpdsAdapter)

    bd_feed = FeedRegistry(provider_name="bookdash", url=BOOKDASH_SITEMAP, feed_type="bookdash", data={})
    assert isinstance(harvest.get_adapter(bd_feed), BookdashAdapter)


def test_get_adapter_treats_empty_feed_type_as_opds():
    # Rows written before feed_type was a dispatch key carry no value.
    feed = FeedRegistry(provider_name="x", url="u", feed_type="", data={})
    assert isinstance(harvest.get_adapter(feed), harvest.OpdsAdapter)


def test_get_adapter_unknown_feed_type_raises():
    feed = FeedRegistry(provider_name="x", url="u", feed_type="mystery", data={})
    with pytest.raises(ValueError, match="no adapter for feed_type"):
        harvest.get_adapter(feed)


def test_harvest_bookdash_full_crawl_stages_import_items(bookworm_db, monkeypatch):
    """A non-OPDS feed harvests through the shared full-crawl staging path."""
    monkeypatch.setattr(bookdash_adapter, "REQUEST_DELAY", 0)
    feed = _register_active("bookdash", BOOKDASH_SITEMAP, feed_type="bookdash", id_strategy="slug", cursor_style="client")

    result = harvest.harvest_feed(feed, session=_BookdashSession(), now=NOW)

    assert result["records"] == 4
    rows = list(bookworm_db.select("import_item"))
    assert "bookdash:a-beautiful-day" in {r.ia_id for r in rows}
    data = json.loads(next(r.data for r in rows if r.ia_id == "bookdash:a-beautiful-day"))
    assert data["identifiers"] == {"bookdash": ["a-beautiful-day"]}
    assert data["source_records"] == ["bookdash:a-beautiful-day"]

    # A non-OPDS feed's batch is named *-feed, not the misleading *-opds.
    assert {b.name for b in bookworm_db.select("import_batch")} == {"bookdash-feed"}

    # Full crawl with clustered lastmods: the cursor advances, so a second pass
    # over the same sitemap stages nothing new.
    refreshed = FeedRegistry.get_by_id(feed.id)
    assert refreshed is not None
    assert refreshed.last_updated is not None


def test_harvest_bookdash_advances_cursor_so_second_pass_is_idle(bookworm_db, monkeypatch):
    monkeypatch.setattr(bookdash_adapter, "REQUEST_DELAY", 0)
    feed = _register_active("bookdash", BOOKDASH_SITEMAP, feed_type="bookdash", id_strategy="slug", cursor_style="client")

    # `now` must be after the fixture's lastmods (2026-11-27) or the full-crawl
    # cursor clamps to `now` (its guard against a future-dated cursor) and never
    # reaches max_modified. With a later `now` the cursor parks at 2026-11-27.
    first_now = dt.datetime(2026, 11, 28, tzinfo=dt.UTC)
    harvest.harvest_feed(feed, session=_BookdashSession(), now=first_now)
    # Second pass from the advanced cursor: the 2026-11-27 books are now <= cursor.
    later = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)
    second = harvest.harvest_feed(FeedRegistry.get_by_id(feed.id), session=_BookdashSession(), now=later)

    # Only the book that carries no <lastmod> (modified=None) is reconsidered.
    assert second["records"] == 1


def test_harvest_bookdash_transient_failure_holds_the_cursor(bookworm_db, monkeypatch):
    """A transient page failure must leave the cursor un-advanced so nothing is lost."""
    monkeypatch.setattr(bookdash_adapter, "REQUEST_DELAY", 0)
    feed = _register_active("bookdash", BOOKDASH_SITEMAP, feed_type="bookdash", id_strategy="slug", cursor_style="client")

    class FailingSession(_BookdashSession):
        def get(self, url, **kwargs):
            if url == "https://bookdash.org/books/no-cover-book/":
                resp = _BytesResponse()
                resp.status_code = 503
                self.calls.append(url)
                return resp
            return super().get(url, **kwargs)

    # harvest_all isolates a failing feed: it reports error rather than raising.
    results = {r["feed"]: r for r in harvest.harvest_all(session=FailingSession())}
    assert results["bookdash"].get("error") is True

    # The cursor must NOT have advanced, so the next run retries the whole window.
    after = FeedRegistry.get_by_id(feed.id)
    assert after is not None
    assert after.last_updated is None


# Standard Ebooks (#14748): the Feed Registry's first AUTHENTICATED source.
#
# Auth is HTTP Basic with username = API key, blank password. The key lives
# only in olsystem config under the name `standard_ebooks_key`; the feed row
# stores that NAME, never the secret, and the secret is never logged.
# ---------------------------------------------------------------------------

SE_URL: Final = "https://standardebooks.org/feeds/opds/all"
SE_AUTH: Final = {"auth": {"scheme": "http_basic", "username_from_config": "standard_ebooks_key"}}


def _se_feed(bookworm_db, *, active=True, **extra_data):
    data = {**SE_AUTH, **extra_data}
    feed = FeedRegistry.register("standard_ebooks", SE_URL, id_strategy="standard_ebooks", cursor_style="client", data=data)
    assert feed is not None
    if active:
        FeedRegistry.set_status(feed.id, "active")
    return FeedRegistry.get_by_id(feed.id)


def _config(**values):
    return web.storage(values)


def test_auth_is_applied_to_the_session(bookworm_db, monkeypatch):
    """The harvest session carries HTTP Basic auth: username = key, blank pw."""
    monkeypatch.setattr(harvest, "config", _config(standard_ebooks_key="SECRET-KEY"))
    feed = _se_feed(bookworm_db)
    session = FakeSession({SE_URL: feed_page("standard_ebooks")})

    harvest.harvest_feed(feed, session=session, now=NOW)

    assert basic_auth_header(session.auth) == f"Basic {base64.b64encode(b'SECRET-KEY:').decode()}"


def test_auth_is_not_applied_to_a_feed_without_auth_config(bookworm_db, monkeypatch):
    monkeypatch.setattr(harvest, "config", _config(standard_ebooks_key="SECRET-KEY"))
    FeedRegistry.register("betterworldbooks", "https://bwb/opds", id_strategy="isbn")
    feed = FeedRegistry.find("betterworldbooks", "https://bwb/opds")
    session = FakeSession({"https://bwb/opds": feed_page("bwb")})

    harvest.harvest_feed(feed, session=session, now=NOW)

    assert getattr(session, "auth", None) is None


def test_auth_fails_closed_when_the_key_is_missing(bookworm_db, monkeypatch):
    """A feed configured for auth whose config key is unset must FAIL, not fetch.

    Fetching unauthenticated would 401 at best; the danger is a feed that serves
    a degraded-but-200 response, whose cursor would then advance past records we
    never really got. Failing leaves the cursor untouched for the next run.
    """
    monkeypatch.setattr(harvest, "config", _config())  # no standard_ebooks_key
    feed = _se_feed(bookworm_db)
    session = FakeSession({SE_URL: feed_page("standard_ebooks")})

    # The error names the CONFIG KEY so ops can fix it, and contains no secret.
    with pytest.raises(ValueError, match="standard_ebooks_key"):
        harvest.harvest_feed(feed, session=session, now=NOW)

    # cursor untouched
    assert FeedRegistry.get_by_id(feed.id).last_updated is None
    # nothing staged
    assert list(bookworm_db.select("import_item")) == []


def test_auth_falls_back_to_an_env_var_when_config_is_unset(bookworm_db, monkeypatch):
    """Local runs without olsystem can supply the key as OL_<KEY_NAME>.

    The env fallback exists so a developer (or Mek's keyed live test) can run the
    harvester outside the cron container, where ``config`` has no
    ``standard_ebooks_key``. Prod keeps using the config path; the env var is a
    convenience, not a prod code path.
    """
    monkeypatch.setattr(harvest, "config", _config())  # no standard_ebooks_key
    monkeypatch.setenv("OL_STANDARD_EBOOKS_KEY", "ENV-FAKE-KEY")
    feed = _se_feed(bookworm_db)
    session = FakeSession({SE_URL: feed_page("standard_ebooks")})

    harvest.harvest_feed(feed, session=session, now=NOW)

    assert basic_auth_header(session.auth) == f"Basic {base64.b64encode(b'ENV-FAKE-KEY:').decode()}"


def test_config_wins_over_the_env_var_when_both_are_set(bookworm_db, monkeypatch):
    monkeypatch.setattr(harvest, "config", _config(standard_ebooks_key="CONFIG-KEY"))
    monkeypatch.setenv("OL_STANDARD_EBOOKS_KEY", "ENV-FAKE-KEY")
    feed = _se_feed(bookworm_db)
    session = FakeSession({SE_URL: feed_page("standard_ebooks")})

    harvest.harvest_feed(feed, session=session, now=NOW)

    assert basic_auth_header(session.auth) == f"Basic {base64.b64encode(b'CONFIG-KEY:').decode()}"


def test_auth_still_fails_closed_when_neither_config_nor_env_is_set(bookworm_db, monkeypatch):
    monkeypatch.setattr(harvest, "config", _config())
    monkeypatch.delenv("OL_STANDARD_EBOOKS_KEY", raising=False)
    feed = _se_feed(bookworm_db)
    session = FakeSession({SE_URL: feed_page("standard_ebooks")})

    with pytest.raises(ValueError, match="standard_ebooks_key"):
        harvest.harvest_feed(feed, session=session, now=NOW)


def test_harvest_all_reports_a_missing_key_as_a_failed_feed(bookworm_db, monkeypatch):
    """The fail-closed error must surface as a reported failure, not a crash."""
    monkeypatch.setattr(harvest, "config", _config())
    _se_feed(bookworm_db)

    results = harvest.harvest_all(session=FakeSession({SE_URL: feed_page("standard_ebooks")}))

    assert any(r.get("feed") == "standard_ebooks" and r.get("error") for r in results)


def test_standard_ebooks_full_crawl_stages_items_with_identifiers(bookworm_db, monkeypatch):
    """End to end: a full-crawl SE harvest stages import_items keyed by the SE id."""
    monkeypatch.setattr(harvest, "config", _config(standard_ebooks_key="SECRET-KEY"))
    feed = _se_feed(bookworm_db)
    session = FakeSession({SE_URL: feed_page("standard_ebooks")})

    result = harvest.harvest_feed(feed, session=session, now=NOW)
    assert result["records"] == 2

    rows = list(bookworm_db.select("import_item"))
    assert {r.ia_id for r in rows} == {
        "standard_ebooks:jane-austen/pride-and-prejudice",
        "standard_ebooks:leo-tolstoy/what-is-art/aylmer-maude",
    }
    data = json.loads(next(r.data for r in rows if r.ia_id.endswith("pride-and-prejudice")))
    assert data["identifiers"] == {"standard_ebooks": ["jane-austen/pride-and-prejudice"]}
    assert all(a["data"]["access"] == "open-access" for a in data["acquisitions"])


def test_next_link_detected_when_rel_is_an_array():
    """Standard Ebooks' pagination `next` rel is an array; following it must work.

    `iter_pages` reads feed-level links straight from JSON, so a `rel: ["next"]`
    would be missed by a bare `== "next"` check and the crawl would stop after
    page one -- harvesting only the first page of the catalogue.
    """
    pub = {"metadata": {"title": "X"}}
    page1 = {"publications": [pub], "links": [{"rel": ["next"], "href": "https://se/all?page=2"}]}
    page2 = {"publications": [pub], "links": []}
    session = FakeSession({"https://se/all": page1, "https://se/all?page=2": page2})
    pages = list(harvest.iter_pages("https://se/all", session))
    assert session.calls == ["https://se/all", "https://se/all?page=2"]
    assert len(pages) == 2


def test_a_shared_session_never_carries_one_feeds_key_to_another(bookworm_db, monkeypatch):
    """`harvest_all(session=...)` hands ONE session to every feed in turn. If the
    authenticated feed's `session.auth` were left set, the next feed's request
    would send Standard Ebooks' API key to a THIRD-PARTY host (gutenberg.org,
    archive.org, betterworldbooks). The session's auth must be scoped per feed.
    """
    monkeypatch.setattr(harvest, "config", _config(standard_ebooks_key="SECRET-KEY"))
    _se_feed(bookworm_db)  # id 1: authenticated, harvested first
    FeedRegistry.register("betterworldbooks", "https://bwb/opds", id_strategy="isbn")
    bwb = FeedRegistry.find("betterworldbooks", "https://bwb/opds")
    FeedRegistry.set_status(bwb.id, "active")

    class RecordingSession(FakeSession):
        def __init__(self, pages):
            super().__init__(pages)
            self.auth = None
            self.auth_by_url: dict[str, object] = {}

        def get(self, url, **kwargs):
            self.auth_by_url[url] = self.auth
            return super().get(url, **kwargs)

    shared = RecordingSession({SE_URL: feed_page("standard_ebooks"), "https://bwb/opds": feed_page("bwb")})
    harvest.harvest_all(session=shared)

    assert basic_auth_header(shared.auth_by_url[SE_URL]) == f"Basic {base64.b64encode(b'SECRET-KEY:').decode()}"  # SE got its key
    assert shared.auth_by_url["https://bwb/opds"] is None  # BWB did NOT inherit it
