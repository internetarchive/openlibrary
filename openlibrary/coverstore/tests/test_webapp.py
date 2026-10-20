import asyncio
import datetime as dt
import logging
from typing import ClassVar

import pytest
import web
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from openlibrary.coverstore import code, config
from openlibrary.utils import saturation_metrics


def make_app() -> FastAPI:
    app = FastAPI()
    app.include_router(code.router)
    return app


class TestWebapp:
    def test_get(self):
        assert TestClient(make_app()).get("/").status_code == 200


class TestCoverRouting:
    """The cover filename patterns are the part of the web.py -> FastAPI port that
    can silently change meaning, so pin the parsing down."""

    @pytest.fixture
    def client(self, monkeypatch):
        served = {}

        async def fake_serve_cover(request, category, key, value, size, default):
            served.update(category=category, key=key, value=value, size=size, default=default)
            return Response(status_code=204)

        monkeypatch.setattr(code, "_serve_cover", fake_serve_cover)
        client = TestClient(make_app())
        client.served = served
        return client

    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            ("/b/id/12345-M.jpg", ("b", "id", "12345", "M")),
            ("/b/id/12345.jpg", ("b", "id", "12345", "")),
            # a greedy value must not eat the size out of a hyphenated ISBN
            ("/b/isbn/978-0-14-118776-1-M.jpg", ("b", "isbn", "978-0-14-118776-1", "M")),
            # ...nor treat its last segment as a size when no size was asked for
            ("/b/isbn/978-0-14-118776-1.jpg", ("b", "isbn", "978-0-14-118776-1", "")),
            # an unknown size is part of the value, not a size
            ("/b/id/123-X.jpg", ("b", "id", "123-X", "")),
            ("/a/olid/OL1A-S.jpg", ("a", "olid", "OL1A", "S")),
        ],
    )
    def test_cover_path_parsing(self, client, path, expected):
        assert client.get(path).status_code == 204
        served = client.served
        assert (served["category"], served["key"], served["value"], served["size"]) == expected

    def test_default_param(self, client):
        client.get("/b/id/1-M.jpg?default=false")
        assert client.served["default"] == "false"


class TestUploadedCoverRedirect:
    """Covers past 8M that have been uploaded to archive.org are served as a redirect.

    web.py set the cache headers before returning it, making the redirect itself
    cacheable; a 302 is not cacheable by default, so dropping them would send every
    view of a recent cover back to the origin.
    """

    @pytest.fixture
    def client(self, monkeypatch):
        details = web.storage(
            id=12_000_000,
            uploaded=True,
            created=dt.datetime(2021, 9, 26, 0, 45, 9),
            filename="x.jpg",
        )
        monkeypatch.setattr(code, "get_details", lambda coverid, size="": details)
        return TestClient(make_app())

    def test_redirect_keeps_the_cache_headers(self, client):
        r = client.get("/b/id/12000000-M.jpg", follow_redirects=False)
        assert r.status_code == 302
        assert "archive.org" in r.headers["location"]
        assert r.headers["cache-control"] == "public"
        assert r.headers["etag"] == '"12000000-m"'
        assert r.headers["last-modified"] == "Sun, 26 Sep 2021 00:45:09 GMT"
        assert r.headers["expires"]

    def test_redirect_still_honours_conditional_requests(self, client):
        r = client.get("/b/id/12000000-M.jpg", headers={"If-None-Match": '"12000000-m"'}, follow_redirects=False)
        assert r.status_code == 304


class TestTarFilenameWithNullSizedFilename:
    """A row with a tar-style filename and a NULL filename_<size> must 404, not 500.

    read_image() falls back to "<filename>-<SIZE>.jpg" when the size-specific
    column is NULL. On a tar-style filename that produces
    "covers_0003_38.tar:512:3-L.jpg", and read_file() takes the last
    colon-separated segment as the byte count -- so int("3-L.jpg") raises
    ValueError. That is not an OSError, so it used to escape the handler and
    surface as a 500 on a cover that simply isn't there.
    """

    @pytest.fixture
    def client(self, monkeypatch, tmpdir, image_dir):
        # The tar has to exist: read_file() opens it before parsing the size, so
        # without it the failure would be an ordinary OSError and already a 404.
        tar_dir = tmpdir.join("items").mkdir("covers_0003")
        tar_dir.join("covers_0003_38.tar").write_binary(b"\0" * 1024)

        details = web.storage(
            id=3_385_000,
            uploaded=False,
            created=datetime.datetime(2021, 9, 26, 0, 45, 9),
            filename="covers_0003_38.tar:512:3",
            filename_l=None,
        )
        monkeypatch.setattr(code, "get_details", lambda coverid, size="": details)
        monkeypatch.setattr(code, "is_cover_in_cluster", lambda coverid: False)
        return TestClient(make_app())

    def test_unparseable_size_is_a_404(self, client):
        assert client.get("/b/id/3385000-L.jpg").status_code == 404

    def test_unparseable_size_is_logged(self, client, caplog):
        # A malformed row looks like any missing cover to the client, so the log is
        # the only way to find it.
        with caplog.at_level(logging.WARNING, logger="coverstore"):
            client.get("/b/id/3385000-L.jpg")
        assert "cover 3385000: unreadable l filename 'covers_0003_38.tar:512:3'" in caplog.text


class TestProxyScheme:
    """nginx terminates TLS and proxies to us over plain http. The archive.org
    redirects are built from request.url.scheme, so if the scheme doesn't survive the
    proxy hop we hand browsers an http:// URL from an https page and they block it as
    mixed content. This is why covers_nginx.conf must send X-Forwarded-Proto."""

    @pytest.fixture
    def client(self, monkeypatch):
        from openlibrary.coverstore import config
        from openlibrary.coverstore.asgi_app import create_app

        monkeypatch.setattr(config, "max_coveritem_index", 100, raising=False)
        monkeypatch.setattr(code.db, "details", lambda i: None)
        return TestClient(create_app())

    @pytest.mark.parametrize(
        ("headers", "expected"),
        [
            ({"X-Forwarded-Proto": "https"}, "https://"),
            ({"X-Forwarded-Proto": "http"}, "http://"),
            ({}, "http://"),
            # X-Scheme was web.py's spelling and is no longer honoured; covers_nginx.conf
            # still sends it alongside X-Forwarded-Proto so a rollback to web.py works.
            ({"X-Scheme": "https"}, "http://"),
        ],
    )
    def test_cluster_redirect_scheme(self, client, headers, expected):
        r = client.get("/b/id/240727-L.jpg", headers=headers, follow_redirects=False)
        assert r.status_code == 302
        assert r.headers["location"].startswith(expected), r.headers["location"]


class TestMissingClusterItems:
    """archive.org has no olcovers338-olcovers368, so L and original covers 3,380,000-3,689,999
    must be served from the local tars instead of redirected there (#13770)."""

    @pytest.fixture
    def client(self, monkeypatch, tmp_path):
        monkeypatch.setattr(config, "max_coveritem_index", 713, raising=False)
        monkeypatch.setattr(config, "data_root", str(tmp_path))
        placeholder = tmp_path / "default.jpg"
        placeholder.write_bytes(b"placeholder")
        monkeypatch.setattr(config, "default_image", str(placeholder), raising=False)
        monkeypatch.setattr(code.db, "details", lambda i: None)
        code.get_tar_index.cache_clear()
        yield TestClient(make_app())
        code.get_tar_index.cache_clear()

    @staticmethod
    def write_tar(data_root, coverid, prefix, content):
        """Writes a one-image tar and its index, where get_tar_filename will look."""
        name = "%010d" % coverid
        item_dir = data_root / "items" / f"{prefix}_{name[:4]}"
        item_dir.mkdir(parents=True)
        stem = f"{prefix}_{name[:4]}_{name[4:6]}"
        (item_dir / f"{stem}.tar").write_bytes(b"\0" * 512 + content)
        (item_dir / f"{stem}.index").write_text(f"{name}.jpg\t512\t{len(content)}\n")

    @pytest.mark.parametrize("suffix", ["-L", ""])
    @pytest.mark.parametrize("cover_id", [3_380_000, 3_685_000, 3_689_999])
    def test_ids_in_the_gap_are_not_redirected(self, client, cover_id, suffix):
        r = client.get(f"/b/id/{cover_id}{suffix}.jpg?default=false", follow_redirects=False)
        assert r.status_code == 404
        assert "location" not in r.headers

    @pytest.mark.parametrize("suffix", ["-L", ""])
    @pytest.mark.parametrize(("cover_id", "item"), [(3_379_999, 337), (3_690_000, 369)])
    def test_ids_either_side_of_the_gap_still_redirect(self, client, cover_id, item, suffix):
        r = client.get(f"/b/id/{cover_id}{suffix}.jpg", follow_redirects=False)
        assert r.status_code == 302
        assert f"/olcovers{item}/olcovers{item}{suffix}.zip/" in r.headers["location"]

    @pytest.mark.parametrize(("suffix", "prefix"), [("-L", "l_covers"), ("", "covers")])
    def test_a_gap_id_is_served_from_the_local_tar(self, client, tmp_path, suffix, prefix):
        self.write_tar(tmp_path, 3_385_000, prefix, b"the real cover")
        r = client.get(f"/b/id/3385000{suffix}.jpg", follow_redirects=False)
        assert r.status_code == 200
        assert r.content == b"the real cover"

    @pytest.mark.parametrize("suffix", ["-L", ""])
    def test_a_gap_id_with_no_local_copy_gets_the_placeholder(self, client, suffix):
        r = client.get(f"/b/id/3385000{suffix}.jpg", follow_redirects=False)
        assert r.status_code == 200
        assert r.content == b"placeholder"


class TestHeadAndOptions:
    """web.py's handle_class mapped HEAD onto GET, and CORSProcessor(cors_everything=True)
    answered every OPTIONS and stamped every response. FastAPI does neither by default."""

    @pytest.fixture
    def client(self, monkeypatch):
        from openlibrary.coverstore.asgi_app import create_app

        async def fake_serve_cover(*a):
            return Response(status_code=200, content=b"jpeg", media_type="image/jpeg")

        monkeypatch.setattr(code, "_serve_cover", fake_serve_cover)
        monkeypatch.setattr(code, "db", type("db", (), {"query": staticmethod(lambda *a, **kw: [])}))
        return TestClient(create_app())

    GET_ROUTES: ClassVar = ["/", "/b/id/1-M.jpg", "/b/id/1.jpg", "/b/query"]

    @pytest.mark.parametrize("path", GET_ROUTES)
    def test_head_matches_get_status(self, client, path):
        assert client.head(path).status_code == client.get(path).status_code == 200

    @pytest.mark.parametrize("path", GET_ROUTES)
    def test_head_sends_no_body(self, client, path):
        assert client.head(path).content == b""

    def test_head_on_a_post_only_route_is_405(self, client):
        assert client.head("/b/upload2").status_code == 405

    @pytest.mark.parametrize("path", ["/", "/b/id/1-M.jpg", "/b/query", "/b/upload2"])
    def test_bare_options_is_answered(self, client, path):
        # no Origin, so CORSMiddleware ignores it; web.py answered these with a 200
        r = client.options(path)
        assert (r.status_code, r.headers.get("access-control-allow-origin")) == (200, "*")

    def test_preflight_is_still_owned_by_cors_middleware(self, client):
        """The cors_everything middleware must sit *inside* CORSMiddleware. Registered the
        other way round it swallows every OPTIONS, and real preflights lose
        Access-Control-Allow-Headers, which makes a browser reject them."""
        r = client.options(
            "/b/id/1-M.jpg",
            headers={
                "Origin": "https://example.com",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "Content-Type",
            },
        )
        assert "Content-Type" in r.headers.get("access-control-allow-headers", "")

    def test_options_preflight(self, client):
        r = client.options(
            "/b/id/1-M.jpg",
            headers={"Origin": "https://example.com", "Access-Control-Request-Method": "GET"},
        )
        assert r.status_code == 200
        assert r.headers["access-control-allow-origin"] == "*"
        assert "GET" in r.headers["access-control-allow-methods"]

    @pytest.mark.parametrize("path", ["/", "/b/id/1-M.jpg", "/b/query"])
    @pytest.mark.parametrize("origin", [None, "https://example.com"])
    def test_acao_is_sent_whether_or_not_an_origin_is_present(self, client, path, origin):
        # unconditional, so a cache can't store an Origin-less response and replay it
        # to a cross-origin request without the header
        r = client.get(path, headers={"Origin": origin} if origin else None)
        assert r.headers.get("access-control-allow-origin") == "*"


class TestCoverCategory:
    """Only books/authors/works exist as categories; anything else must not route."""

    @pytest.fixture
    def client(self, monkeypatch):
        async def fake_serve_cover(*a):
            return Response(status_code=204)

        monkeypatch.setattr(code, "_serve_cover", fake_serve_cover)
        return TestClient(make_app())

    @pytest.mark.parametrize("category", ["a", "b", "w"])
    def test_real_categories_route(self, client, category):
        assert client.get(f"/{category}/id/1-M.jpg").status_code == 204

    @pytest.mark.parametrize("path", ["/x/id/1-M.jpg", "/bb/id/1-M.jpg", "/B/id/1-M.jpg", "/b2/id/1-M.jpg"])
    def test_unknown_categories_are_rejected(self, client, path):
        # 422 from the Literal; no real traffic reaches these, so the code needn't be a 404
        assert client.get(path).status_code == 422

    def test_unknown_category_cannot_reach_upload(self, monkeypatch):
        monkeypatch.setattr(code, "save_image", lambda *a, **kw: pytest.fail("must not reach save_image"))
        assert TestClient(make_app()).post("/x/upload2", files={"data": b"x"}).status_code == 422

    @pytest.mark.asyncio
    @pytest.mark.parametrize("category", ["a", "b", "w"])
    async def test_olid_lookup_uses_the_right_prefix(self, monkeypatch, category):
        seen = []

        async def fake_get_cover_id(olkeys):
            seen.extend(olkeys)

        monkeypatch.setattr(code, "get_cover_id", fake_get_cover_id)
        await code._query(category, "olid", "OL1X")
        assert seen == [{"a": "/authors/OL1X", "b": "/books/OL1X", "w": "/works/OL1X"}[category]]


class TestIaCovers:
    """archive.org only derives page images at a named size."""

    @pytest.fixture
    def client(self, monkeypatch):
        async def fake_ia_url(identifier, size):
            return f"https://ia/{identifier}-{size}"

        monkeypatch.setattr(code, "get_ia_cover_url", fake_ia_url)
        monkeypatch.setattr(code, "get_details", lambda coverid, size="": None)
        return TestClient(make_app())

    @pytest.mark.parametrize("size", ["S", "M", "L"])
    def test_sized_ia_request_redirects(self, client, size):
        r = client.get(f"/b/ia/someitem-{size}.jpg", follow_redirects=False)
        assert (r.status_code, r.headers["location"]) == (302, f"https://ia/someitem-{size}")

    def test_size_less_ia_request_falls_through(self, client):
        # there is no original-size page image; this used to raise KeyError -> 500
        assert client.get("/b/ia/someitem.jpg").status_code in (200, 404)


class TestIaCoverUrl:
    """Exercises the real get_ia_cover_url, stubbing only the HTTP transport --
    stubbing the function itself would miss anything wrong inside it."""

    @staticmethod
    def _patch_transport(monkeypatch, payload):
        import httpx2

        from openlibrary.coverstore import utils as cutils

        def handler(request):
            return httpx2.Response(200, json=payload)

        client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        monkeypatch.setattr(cutils, "get_async_session", lambda: client)
        monkeypatch.setattr(code, "get_async_session", lambda: client)

    SCANNED: ClassVar = {"result": {"mediatype": "texts", "repub_state": "4", "imagecount": "100"}}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("size", "expected"), [("S", "w116_h58"), ("M", "w180_h360"), ("L", "w500_h500")])
    async def test_scanned_text_item(self, monkeypatch, size, expected):
        self._patch_transport(monkeypatch, self.SCANNED)
        url = await code.get_ia_cover_url("someitem", size)
        assert url == f"https://archive.org/download/someitem/page/cover_{expected}.jpg"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [
            {"result": {"mediatype": "movies", "repub_state": "4", "imagecount": "1"}},
            {"result": {"mediatype": "texts", "repub_state": "2", "imagecount": "1"}},
            {"result": {"mediatype": "texts", "repub_state": "4"}},  # no imagecount: not scanned yet
            {},
        ],
    )
    async def test_items_without_a_usable_cover(self, monkeypatch, payload):
        self._patch_transport(monkeypatch, payload)
        assert await code.get_ia_cover_url("someitem", "M") is None

    @pytest.mark.asyncio
    async def test_network_failure_is_swallowed(self, monkeypatch):
        import httpx2

        from openlibrary.coverstore import utils as cutils

        def boom(request):
            raise httpx2.ConnectTimeout("archive.org is down")

        client = httpx2.AsyncClient(transport=httpx2.MockTransport(boom))
        monkeypatch.setattr(cutils, "get_async_session", lambda: client)
        monkeypatch.setattr(code, "get_async_session", lambda: client)
        # httpx2.RequestError is not an OSError, unlike requests' -- easy to miss when porting
        assert await code.get_ia_cover_url("someitem", "M") is None


class TestCoverKeyCasing:
    """Uppercase keys are a steady slice of production traffic (ISBN/ID/OLID)."""

    @pytest.mark.parametrize("key", ["isbn", "ISBN", "Isbn"])
    def test_key_is_lowercased_before_lookup(self, monkeypatch, key):
        seen = {}

        async def fake_query(category, key, value):
            seen.update(category=category, key=key, value=value)

        monkeypatch.setattr(code, "_query", fake_query)
        TestClient(make_app()).get(f"/b/{key}/978-0-14-118776-1-M.jpg")
        # hyphens stripped, and the key normalized so the isbn branch is reached
        assert seen == {"category": "b", "key": "isbn", "value": "9780141187761"}

    def test_uppercase_id_key_skips_lookup(self, monkeypatch):
        async def fail_query(*a):
            pytest.fail("id keys must not hit _query")

        monkeypatch.setattr(code, "_query", fail_query)
        monkeypatch.setattr(code, "get_details", lambda coverid, size="": None)
        assert TestClient(make_app()).get("/b/ID/123-M.jpg").status_code in (200, 404)


class TestQueryCallback:
    @pytest.fixture
    def client(self, monkeypatch):
        monkeypatch.setattr(code, "db", type("db", (), {"query": staticmethod(lambda *a, **kw: [])}))
        return TestClient(make_app())

    def test_valid_callback_wraps_the_json(self, client):
        response = client.get("/b/query", params={"callback": "handle_covers"})
        assert response.status_code == 200
        assert response.text == "handle_covers([]);"
        assert response.headers["X-Content-Type-Options"] == "nosniff"

    def test_invalid_callback_is_rejected(self, client):
        response = client.get("/b/query", params={"callback": "alert(1)//"})
        assert response.status_code == 400
        assert "alert" not in response.text


def test_database_queries_and_blocked_time_are_measured(monkeypatch, tmp_path):
    from openlibrary.coverstore.asgi_app import create_app

    db = web.database(dbn="sqlite", db=str(tmp_path / "covers.db"))
    db.query("CREATE TABLE cover (id INTEGER)")
    monkeypatch.setattr(code.db, "_db", db)

    def count(name, **labels):
        return REGISTRY.get_sample_value(name, labels) or 0

    with TestClient(create_app()) as client:
        queries = count("ol_backend_call_seconds_count", server="covers", call="db-legacy", outcome="ok")
        lag_samples = count("ol_event_loop_lag_seconds_count")
        assert client.get("/b/id/1.json").status_code == 404
        client.portal.call(asyncio.sleep, 3 * saturation_metrics.SAMPLE_INTERVAL)
    assert count("ol_backend_call_seconds_count", server="covers", call="db-legacy", outcome="ok") == queries + 1
    assert count("ol_event_loop_lag_seconds_count") > lag_samples
