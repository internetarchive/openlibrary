"""Live parse test for the Book Dash adapter.

Opt-in only: skipped unless ``RUN_LIVE_FEED_TESTS=1`` (gate owned by
``openlibrary/bookworm/tests/conftest.py``), so normal runs and CI never touch
bookdash.org.

Captured fixtures (``samples/bookdash/``) pin the parser's behaviour, but they
freeze the site's shape at capture time. This test is the live counterpart: it
fetches a *single* real book (one sitemap request + one book-page request -- NOT
a crawl) and asserts on the fields we actually import, so the next time
bookdash.org changes shape it FAILS LOUDLY here instead of silently degrading a
scheduled harvest. The ``<picture>``-element cover drift we already hit by hand
would be caught automatically by this test.

Run it:

    RUN_LIVE_FEED_TESTS=1 pytest openlibrary/bookworm/tests/adapters/test_bookdash_live.py
"""

import pytest
import requests

from openlibrary.bookworm.adapters.bookdash import (
    PROVIDER_NAME,
    SITEMAP_URL,
    parse_book_page,
    parse_sitemap,
    to_import_record,
)

# A single page-load's worth of requests, so we are a polite guest, never a crawler.
_TIMEOUT = 30
# Generic client name -- no personal/project-identifying detail in the UA.
_HEADERS = {"User-Agent": "OpenLibrary-FeedRegistry-LiveTest"}

# Captured at import, before the autouse ``no_requests`` fixture (openlibrary/
# conftest.py) patches it out -- so a live test can deliberately restore real
# networking for itself without unblocking the network for any other test.
_REAL_SESSION_REQUEST = requests.sessions.Session.request


@pytest.fixture
def allow_live_network(monkeypatch):
    """Undo the global network block for this one opt-in live test.

    Requested explicitly (not autouse), so network stays blocked everywhere else.
    """
    monkeypatch.setattr("requests.sessions.Session.request", _REAL_SESSION_REQUEST)


@pytest.mark.live
def test_bookdash_live_one_book_still_parses(allow_live_network):
    """Fetch ONE live Book Dash book and assert the fields we import survive.

    Two requests total (sitemap + one book page), one book -- deliberately not a
    crawl. Asserts title, the ``<image:image>``-sourced cover, and
    ``identifiers.bookdash``: the exact fields a site redesign would break.
    """
    session = requests.Session()
    session.headers.update(_HEADERS)

    # 1. Sitemap (shape guard): still XML, still has book <url> entries, and the
    #    first real entry still carries an <image:image>/<image:loc> cover.
    sitemap_resp = session.get(SITEMAP_URL, timeout=_TIMEOUT)
    sitemap_resp.raise_for_status()
    entries = parse_sitemap(sitemap_resp.content)
    assert entries, f"{SITEMAP_URL} parsed to zero book entries -- sitemap shape changed"

    entry = entries[0]
    assert entry.url.startswith("https://bookdash.org/"), entry.url
    assert entry.cover, f"first sitemap entry has no <image:image> cover: {entry.url}"
    assert entry.cover.startswith("https://bookdash.org/"), entry.cover

    # 2. One book page (shape guard): still parses to a title, authors, and the
    #    sitemap cover flows through.
    page_resp = session.get(entry.url, timeout=_TIMEOUT)
    page_resp.raise_for_status()
    scraped = parse_book_page(page_resp.text, entry.url, sitemap_cover=entry.cover)

    assert scraped["title"], f"no <h1> title parsed from {entry.url} -- page shape changed"
    assert scraped["cover_url"] == entry.cover, "sitemap <image:image> cover did not reach the scraped record"

    # 3. The import record: what actually lands through the shared staging path.
    record = to_import_record(scraped)
    assert record is not None, f"{entry.url} produced no import record (missing title/slug/authors)"

    slug = entry.url.rstrip("/").split("/")[-1]
    assert record["title"] == scraped["title"]
    assert record["identifiers"] == {PROVIDER_NAME: [slug]}, record.get("identifiers")
    assert record["source_records"] == [f"{PROVIDER_NAME}:{slug}"]
    assert record["authors"], "no authors parsed -- /team-members/ selector may have drifted"
    # Cover is gated on the coverstore allow-list; a bookdash.org cover must pass,
    # so a present <image:image> cover must survive into the record.
    assert record.get("cover") == entry.cover, "allow-listed bookdash cover did not reach the import record"
