"""/show-records/...: the source record behind an edition.

The MARC and `ia:` pages read from archive.org; these tests replace `fetch_bytes` and
infobase, so they test the pages, not the network. The shell around them is
tested in ``test_site_page.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from urllib.parse import quote

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openlibrary.core.shell.user import ShellUser
from openlibrary.fastapi import show_records
from openlibrary.fastapi.shared.site_page import get_shell_user
from openlibrary.fastapi.show_records import pages

if TYPE_CHECKING:
    from fastapi import FastAPI

MARC = (Path(__file__).parents[2] / "catalog/marc/tests/test_data/bin_input/ocm00400866.mrc").read_bytes()
LENGTH = int(MARC[:5])
MARC_URL = f"/show-records/marc_test/records.mrc:0:{LENGTH}"


def http_error(status_code: int) -> httpx2.HTTPStatusError:
    request = httpx2.Request("GET", "https://archive.org/download/x/y")
    return httpx2.HTTPStatusError(str(status_code), request=request, response=httpx2.Response(status_code, request=request))


class FakeFetcher:
    """Stands in for archive.org: returns ``data``, or raises ``error``."""

    def __init__(self, data: bytes = MARC, error: Exception | None = None):
        self.data = data
        self.error = error
        self.calls: list[tuple[str, dict[str, str] | None]] = []

    async def __call__(self, url: str, headers: dict[str, str] | None = None) -> bytes:
        self.calls.append((url, headers))
        if self.error:
            raise self.error
        return self.data


@pytest.fixture
def fetch(monkeypatch: pytest.MonkeyPatch) -> FakeFetcher:
    fetcher = FakeFetcher()
    monkeypatch.setattr(show_records, "fetch_bytes", fetcher)
    return fetcher


@pytest.fixture
def no_editions(monkeypatch: pytest.MonkeyPatch) -> None:
    """No edition was imported from the record, so there is no breadcrumb."""

    async def things(query: dict) -> list[str]:
        return []

    monkeypatch.setattr(show_records.infobase_async, "things", things)


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI], fetch, no_editions) -> TestClient:
    return TestClient(site_page_app(pages))


def test_concurrent_requests_each_get_only_their_own_page(
    site_page_app: Callable[..., FastAPI],
    webpy_leftovers: str,
    fetch_concurrently: Callable[[FastAPI, list[tuple[str, dict[str, str]]]], list[httpx2.Response]],
    no_editions,
):
    """The record comes from this request: never another request's, or web.py's leftovers."""
    n = 12
    responses = fetch_concurrently(site_page_app(pages), [(f"/show-records/amazon:asin-{i:02d}", {}) for i in range(n)])
    for i, response in enumerate(responses):
        html = response.text
        assert response.status_code == 200
        assert webpy_leftovers not in html
        assert f"<h1>Record details of amazon:asin-{i:02d}</h1>" in html
        assert not any(f"amazon:asin-{j:02d}" in html for j in range(n) if j != i)


def test_marc_record_page(client: TestClient):
    response = client.get(MARC_URL)
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    html = response.text
    assert "<title>MARC Record from marc_test | Open Library</title>" in html
    assert "<h1>MARC Record from marc_test</h1>" in html
    # The record id, and a link to the raw record.
    assert f"marc_test/records.mrc:0:{LENGTH}" in html
    assert f'href="/show-records/marc_test/records.mrc:0:{LENGTH}?format=raw"' in html
    assert "LEADER:" in html
    # "Next" is for super-librarians only.
    assert 'class="adminOnly right"' not in html


def test_marc_raw_format_returns_the_record(client: TestClient):
    response = client.get(MARC_URL + "?format=raw")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/marc"
    assert response.content == MARC


def test_marc_invalid_record_shows_the_error_page(site_page_app: Callable[..., FastAPI], no_editions, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(show_records, "fetch_bytes", FakeFetcher(data=b"00005"))
    response = TestClient(site_page_app(pages)).get("/show-records/marc_test/records.mrc:0:5")
    assert response.status_code == 200
    assert "Invalid MARC record." in response.text
    assert "LEADER:" not in response.text


def test_marc_raw_format_returns_a_record_that_does_not_parse(site_page_app: Callable[..., FastAPI], no_editions, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(show_records, "fetch_bytes", FakeFetcher(data=b"00005"))
    response = TestClient(site_page_app(pages)).get("/show-records/marc_test/records.mrc:0:5?format=raw")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/marc"
    assert response.content == b"00005"


def test_ia_invalid_record_shows_the_error_page(site_page_app: Callable[..., FastAPI], no_editions, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(show_records, "fetch_bytes", FakeFetcher(data=b"00005"))
    response = TestClient(site_page_app(pages)).get("/show-records/ia:invalid_item")
    assert response.status_code == 200
    assert "Invalid MARC record." in response.text


def test_marc_page_escapes_the_filename(client: TestClient):
    response = client.get(f"/show-records/marc_{quote('<script>alert(1)</script>')}.mrc:0:{LENGTH}")
    assert response.status_code == 200
    assert "<script>alert(1)</script>" not in response.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text


def test_ia_error_page_escapes_the_item(site_page_app: Callable[..., FastAPI], no_editions, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(show_records, "fetch_bytes", FakeFetcher(data=b"<html>"))
    response = TestClient(site_page_app(pages)).get(f"/show-records/ia:{quote('<img src=x>')}")
    assert "<img src=x>" not in response.text
    assert "ERROR reading MARC for &lt;img src=x&gt;" in response.text


def test_marc_error_page_escapes_the_filename(site_page_app: Callable[..., FastAPI], no_editions, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(show_records, "fetch_bytes", FakeFetcher(data=b"<html>"))
    response = TestClient(site_page_app(pages)).get(f"/show-records/{quote('<img src=x>')}.mrc:0:100")
    assert "<img src=x>" not in response.text
    assert "ERROR reading MARC for &lt;img src=x&gt;.mrc" in response.text


def test_marc_length_mismatch_redirects_to_the_real_length(client: TestClient):
    response = client.get("/show-records/marc_test/records.mrc:0:100", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == MARC_URL


def test_marc_offset_not_at_a_record_shows_the_error_page(site_page_app: Callable[..., FastAPI], no_editions, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(show_records, "fetch_bytes", FakeFetcher(data=MARC[1:]))
    response = TestClient(site_page_app(pages)).get("/show-records/marc_test/records.mrc:1:500", follow_redirects=False)
    assert response.status_code == 200
    assert "ERROR reading MARC for marc_test/records.mrc" in response.text


def test_marc_bad_meta_mrc_redirects_to_the_item(client: TestClient):
    response = client.get("/show-records/isbn_9781555531799_meta.mrc:0:5", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/show-records/ia:isbn_9781555531799"


def test_show_marc_redirects_to_show_records(client: TestClient):
    response = client.get("/show-marc/marc_test/records.mrc:0:100", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/show-records/marc_test/records.mrc:0:100"


def test_marc_timeout_shows_the_archive_org_error(site_page_app: Callable[..., FastAPI], no_editions, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(show_records, "fetch_bytes", FakeFetcher(error=httpx2.ReadTimeout("timed out")))
    response = TestClient(site_page_app(pages)).get(MARC_URL)
    assert response.status_code == 200
    assert "ERROR: archive.org timed out" in response.text


@pytest.mark.parametrize("url", [MARC_URL, "/show-records/ia:isbn_9781555531799"])
def test_connection_error_shows_the_archive_org_error(site_page_app: Callable[..., FastAPI], no_editions, monkeypatch: pytest.MonkeyPatch, url):
    monkeypatch.setattr(show_records, "fetch_bytes", FakeFetcher(error=httpx2.ConnectError("connection refused")))
    response = TestClient(site_page_app(pages)).get(url)
    assert response.status_code == 200
    assert "ERROR: could not reach archive.org" in response.text


def test_marc_http_error_shows_the_archive_org_error(site_page_app: Callable[..., FastAPI], no_editions, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(show_records, "fetch_bytes", FakeFetcher(error=http_error(503)))
    response = TestClient(site_page_app(pages)).get(MARC_URL)
    assert response.status_code == 200
    # Matches requests' error text, not httpx2's longer one.
    assert "ERROR:503 Server Error: Service Unavailable for url: https://archive.org/download/x/y" in response.text


def test_ia_record_page(client: TestClient):
    response = client.get("/show-records/ia:isbn_9781555531799")
    assert response.status_code == 200
    html = response.text
    assert "<title>MARC record from Internet Archive | Open Library</title>" in html
    assert '<td><span class="object">ia:isbn_9781555531799</span></td>' in html
    assert "LEADER:" in html


def test_ia_without_a_marc_record_goes_to_the_item(site_page_app: Callable[..., FastAPI], no_editions, monkeypatch: pytest.MonkeyPatch):
    calls = []

    async def fetch(url: str, headers=None) -> bytes:
        calls.append(url)
        if url.endswith("_meta.mrc"):
            raise http_error(404)
        return b"<metadata/>"

    monkeypatch.setattr(show_records, "fetch_bytes", fetch)
    response = TestClient(site_page_app(pages)).get("/show-records/ia:isbn_9781555531799", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "https://archive.org/details/isbn_9781555531799"
    assert calls == [
        "https://archive.org/download/isbn_9781555531799/isbn_9781555531799_meta.mrc",
        "https://archive.org/download/isbn_9781555531799/isbn_9781555531799_meta.xml",
    ]


def test_ia_missing_item_shows_the_archive_org_error(site_page_app: Callable[..., FastAPI], no_editions, monkeypatch: pytest.MonkeyPatch):
    async def fetch(url: str, headers=None) -> bytes:
        raise http_error(404)

    monkeypatch.setattr(show_records, "fetch_bytes", fetch)
    response = TestClient(site_page_app(pages)).get("/show-records/ia:nonexistent_item")
    assert response.status_code == 200
    assert "ERROR:404 Client Error: Not Found for url: https://archive.org/download/x/y" in response.text


@pytest.mark.parametrize(
    ("record_id", "url"),
    [
        ("amazon:0803226616", "https://www.amazon.com/gp/product/0803226616"),
        ("bwb:9780521281706", "https://www.betterworldbooks.com/product/detail/9780521281706"),
        ("google_books:0803226616", "https://www.googleapis.com/books/v1/volumes?q=isbn:0803226616"),
    ],
)
def test_other_sources_page(client: TestClient, record_id: str, url: str):
    response = client.get(f"/show-records/{record_id}")
    assert response.status_code == 200
    assert f"<h1>Record details of {record_id}</h1>" in response.text
    assert f'This record came from <a href="{url}">{url}</a>.' in response.text


def test_fetch_reads_only_the_record(client: TestClient, fetch):
    client.get(MARC_URL)
    assert fetch.calls == [
        ("https://archive.org/download/marc_test/records.mrc", {"Range": f"bytes=0-{LENGTH + 4}"}),
    ]


def test_fetch_reads_at_least_the_leader(client: TestClient, fetch):
    client.get("/show-records/marc_test/records.mrc:0:0", follow_redirects=False)
    assert fetch.calls == [
        ("https://archive.org/download/marc_test/records.mrc", {"Range": "bytes=0-9"}),
    ]


def test_fetch_reads_at_most_100kb(client: TestClient, fetch):
    """A length taken from the URL is capped, so a bad URL can't ask for the whole file."""
    response = client.get("/show-records/marc_test/records.mrc:0:500000", follow_redirects=False)
    assert fetch.calls == [
        ("https://archive.org/download/marc_test/records.mrc", {"Range": "bytes=0-100004"}),
    ]
    assert response.status_code == 303
    assert response.headers["location"] == MARC_URL


def test_breadcrumb_links_the_edition_imported_from_the_record(site_page_app: Callable[..., FastAPI], fetch, monkeypatch: pytest.MonkeyPatch):
    async def things(query: dict) -> list[str]:
        return ["/books/OL1M"]

    monkeypatch.setattr(show_records.infobase_async, "things", things)
    monkeypatch.setattr(show_records, "get_edition", lambda key: SimpleNamespace(key=key, title="A Book"))

    html = TestClient(site_page_app(pages)).get(MARC_URL).text
    assert '<div class="breadcrumbs"><a href="/books/OL1M">A Book</a> /</div>' in html


def super_librarian_client(site_page_app: Callable[..., FastAPI]) -> TestClient:
    app = site_page_app(pages)
    app.dependency_overrides[get_shell_user] = lambda: ShellUser(
        key="/people/librarian",
        displayname="librarian",
        created=None,
        ia_id=None,
        is_librarian=True,
        is_super_librarian=True,
        open_merges_count=0,
    )
    return TestClient(app)


def test_next_link_is_for_super_librarians_only(site_page_app: Callable[..., FastAPI], fetch, no_editions):
    fetch.data = MARC + b"00626"
    html = super_librarian_client(site_page_app).get(MARC_URL).text
    assert f'<a href="../marc_test/records.mrc:{LENGTH}:626"' in html
    assert 'class="adminOnly right"' in html


def test_no_next_link_to_a_zero_length_record(site_page_app: Callable[..., FastAPI], fetch, no_editions):
    fetch.data = MARC + b"00000"
    html = super_librarian_client(site_page_app).get(MARC_URL).text
    assert 'class="adminOnly right"' not in html


def test_no_next_link_after_the_last_record(site_page_app: Callable[..., FastAPI], fetch, no_editions):
    html = super_librarian_client(site_page_app).get(MARC_URL).text
    assert 'class="adminOnly right"' not in html


def test_templetor_sources_still_exports_the_helpers(render_template):
    """`type/edition/view.html` reads these off the Templetor template; the FastAPI pages import the module."""
    sources = render_template("history/sources", as_string=False)
    record = sources.get_source_record("ia:isbn_9781555531799")
    assert record.url == "/show-records/ia:isbn_9781555531799"
    assert record.source_name == "Internet Archive"
