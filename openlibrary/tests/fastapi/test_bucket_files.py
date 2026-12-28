import pytest

from openlibrary.fastapi import bucket_files
from openlibrary.fastapi.auth import require_librarian
from openlibrary.settings import Settings

SITEINDEX = "/static/sitemaps/siteindex.xml.gz"
PAGE_VIEWS = "/files/pageviews/daily/2026-12-01.parquet"


@pytest.fixture
def published(tmp_path, monkeypatch):
    for name, data in {
        "sitemaps/current/siteindex.xml.gz": b"0123456789",
        "daily/2026-12-01.parquet": b"PAR1",
        "hourly/2026-12-01/05.parquet": b"PAR1",
        "authors/keys.parquet": b"PAR1",
    }.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(data)
    url = tmp_path.as_uri()
    monkeypatch.setattr(bucket_files, "get_settings", lambda: Settings(files_url=url, pageviews_url=url, search_test_url=url))


def test_serves_a_published_sitemap(fastapi_client, published):
    response = fastapi_client.get(SITEINDEX)

    assert (response.status_code, response.content) == (200, b"0123456789")
    assert response.headers["content-type"] == "application/gzip"
    head = fastapi_client.head(SITEINDEX)
    assert (head.status_code, head.headers["content-length"], head.headers["accept-ranges"]) == (200, "10", "bytes")


@pytest.mark.parametrize(
    ("header", "status", "content", "content_range"),
    [
        ("bytes=2-4", 206, b"234", "bytes 2-4/10"),
        ("bytes=7-", 206, b"789", "bytes 7-9/10"),
        ("bytes=-3", 206, b"789", "bytes 7-9/10"),
        ("bytes=0-1,4-5", 200, b"0123456789", None),
    ],
)
def test_range_requests(fastapi_client, published, header, status, content, content_range):
    response = fastapi_client.get(SITEINDEX, headers={"Range": header})

    assert (response.status_code, response.content, response.headers.get("content-range")) == (status, content, content_range)


def test_unsatisfiable_range(fastapi_client, published):
    assert fastapi_client.get(SITEINDEX, headers={"Range": "bytes=10-"}).status_code == 416


def test_range_of_a_replaced_file_gets_the_whole_file(fastapi_client, published):
    response = fastapi_client.get(SITEINDEX, headers={"Range": "bytes=2-4", "If-Range": '"old"'})

    assert (response.status_code, response.content) == (200, b"0123456789")


@pytest.mark.parametrize(("filename", "status"), [("sitemap_works_0001.xml.gz", 404), ("secret.txt", 422)])
def test_serves_nothing_else(fastapi_client, published, filename, status):
    assert fastapi_client.get(f"/static/sitemaps/{filename}").status_code == status


def test_only_librarians_read_page_views(fastapi_client, published, monkeypatch):
    assert fastapi_client.get(PAGE_VIEWS).status_code == 401
    monkeypatch.setitem(fastapi_client.app.dependency_overrides, require_librarian, lambda: None)

    response = fastapi_client.get(PAGE_VIEWS)

    assert (response.content, response.headers["cache-control"]) == (b"PAR1", "private, max-age=3600")
    assert fastapi_client.get("/files/pageviews/hourly/2026-12-01/05.parquet").content == b"PAR1"
    assert fastapi_client.get("/files/pageviews/weekly/2026-12-01.parquet").status_code == 422


def test_testing_can_read_trending_data_with_the_login_cookie(fastapi_client, published, monkeypatch):
    monkeypatch.setitem(fastapi_client.app.dependency_overrides, require_librarian, lambda: None)
    testing = {"Origin": "https://testing.openlibrary.org"}

    preflight = fastapi_client.options(PAGE_VIEWS, headers=testing | {"Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "range"})
    response = fastapi_client.get(PAGE_VIEWS, headers=testing)

    for headers in (preflight.headers, response.headers):
        assert (headers["access-control-allow-origin"], headers["access-control-allow-credentials"]) == (testing["Origin"], "true")
    for path, origin in ((PAGE_VIEWS, "https://example.org"), (SITEINDEX, testing["Origin"])):
        assert fastapi_client.get(path, headers={"Origin": origin}).headers["access-control-allow-origin"] == "*"


def test_anyone_reads_the_search_test_files(fastapi_client, published):
    assert fastapi_client.get("/files/search-test/authors/keys.parquet").content == b"PAR1"
    assert fastapi_client.get("/files/search-test/daily/2026-12-01.parquet").status_code == 422


def test_not_found_when_no_store_is_configured(fastapi_client, monkeypatch):
    monkeypatch.setattr(bucket_files, "get_settings", lambda: Settings(files_url=None))

    assert fastapi_client.get(SITEINDEX).status_code == 404


def test_other_sites_can_make_range_requests(fastapi_client, published):
    origin = {"Origin": "https://example.org"}
    preflight = fastapi_client.options(SITEINDEX, headers=origin | {"Access-Control-Request-Method": "HEAD", "Access-Control-Request-Headers": "range"})

    assert preflight.status_code == 200

    response = fastapi_client.get(SITEINDEX, headers=origin | {"Range": "bytes=2-4"})

    assert response.headers["access-control-allow-origin"] == "*"
    assert "Content-Range" in response.headers["access-control-expose-headers"]
