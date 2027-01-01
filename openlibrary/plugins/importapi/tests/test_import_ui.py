import gzip
import json
import socket
from pathlib import Path
from unittest.mock import MagicMock

import httpx2
import pytest

from openlibrary.plugins.importapi import import_ui
from openlibrary.plugins.importapi.import_ui import (
    GutenbergMetadataProvider,
    ImportPreviewRequest,
    RawJsonMetadataProvider,
    RawMarcMetadataProvider,
)

GUTENBERG_SAMPLE = Path(__file__).parents[3] / "bookworm" / "tests" / "samples" / "gutenberg.json"


@pytest.fixture
def fetched(monkeypatch):
    """Serve the sample publication, recording the URL fetched and the record loaded."""
    calls: dict = {}
    publication = json.loads(GUTENBERG_SAMPLE.read_text())[0]

    def get(url, timeout):
        calls["url"] = url
        response = MagicMock()
        response.json.return_value = publication
        return response

    session = MagicMock()
    session.get.side_effect = get
    monkeypatch.setattr("openlibrary.bookworm.harvest.build_session", lambda: session)

    def load(rec, account_key, save):
        calls["record"] = rec
        calls["save"] = save
        return {"success": True}

    monkeypatch.setattr(import_ui.add_book, "load", load)
    return calls


@pytest.mark.parametrize(
    "identifier",
    ["67979", " 67979 ", "https://www.gutenberg.org/ebooks/67979", "http://gutenberg.org/ebooks/67979/"],
)
def test_gutenberg_preview_fetches_the_publication(fetched, identifier):
    GutenbergMetadataProvider().do_import(identifier, save=False)

    assert fetched["url"] == "https://opds-test.pglaf.org/opds/publications?id=67979"
    assert fetched["save"] is False
    rec = fetched["record"]
    assert rec["identifiers"] == {"project_gutenberg": ["67979"]}
    assert rec["source_records"] == ["project_gutenberg:67979"]
    assert rec["acquisitions"]


@pytest.mark.parametrize("identifier", ["", "abc", "pg67979", "https://evil.test/ebooks/67979"])
def test_gutenberg_preview_rejects_bad_ids(fetched, identifier):
    with pytest.raises(ValueError, match="Invalid Project Gutenberg id"):
        GutenbergMetadataProvider().do_import(identifier, save=False)
    assert "url" not in fetched


def test_gutenberg_is_selectable_by_source_prefix():
    req = ImportPreviewRequest.from_input({"source": "project_gutenberg:67979"})
    assert isinstance(req.metadata_provider, GutenbergMetadataProvider)
    assert req.identifier == "67979"


@pytest.fixture
def loaded(monkeypatch):
    calls: dict = {}

    def load(rec, account_key, save):
        calls["record"] = rec
        calls["save"] = save
        return {"success": True}

    monkeypatch.setattr(import_ui.add_book, "load", load)
    return calls


def test_raw_json_preview_loads_the_record(loaded):
    rec = {
        "title": "A Book",
        "authors": [{"name": "Some Author"}],
        "publish_date": "2001",
        "publishers": ["Pub"],
        "source_records": ["test:123"],
    }
    RawJsonMetadataProvider().do_import(json.dumps(rec, indent=2), save=False)

    assert loaded["save"] is False
    assert loaded["record"]["title"] == "A Book"
    assert loaded["record"]["source_records"] == ["test:123"]


@pytest.mark.parametrize(
    ("identifier", "error"),
    [
        ("", "Invalid JSON"),
        ("not json", "Invalid JSON"),
        ("<?xml version='1.0'?><a/>", "Invalid JSON"),
        ("[1, 2]", "must be a JSON object"),
    ],
)
def test_raw_json_preview_rejects_non_objects(loaded, identifier, error):
    with pytest.raises(ValueError, match=error):
        RawJsonMetadataProvider().do_import(identifier, save=False)
    assert "record" not in loaded


def test_raw_json_is_selectable_by_source_prefix():
    req = ImportPreviewRequest.from_input({"source": 'json:{"title": "a:b"}'})
    assert isinstance(req.metadata_provider, RawJsonMetadataProvider)
    assert req.identifier == '{"title": "a:b"}'


# --- Raw MARC import URL restriction --------------------------------------------
#
# RawMarcMetadataProvider.do_import fetches an attacker-controlled URL server-side.
# The provider must refuse any URL that is not on the Internet Archive download
# allowlist (and any that resolves to a non-public address), without making the
# outbound request, and must not leak the upstream status back to the caller.


def _fake_getaddrinfo(ip):
    """A socket.getaddrinfo stand-in that resolves any host to ``ip`` — lets the
    tests control DNS at the stdlib boundary (no fix-internal symbol referenced,
    so the pre-fix tree runs the same test)."""
    return lambda host, *a, **k: [(2, 1, 6, "", (ip, 0))]


@pytest.fixture
def marc_get(monkeypatch):
    """Record every outbound httpx2 request the MARC provider makes, with archive.org
    resolving to a public IP so the host allowlist is what is under test (not the
    runner's DNS)."""
    calls: list[dict] = []

    class _Stop(Exception):
        """Raised by the stub to stop do_import right after the fetch, so the
        test asserts on the request made rather than on MARC parsing."""

    def fake_send(client, request, **kwargs):
        calls.append(
            {
                "url": str(request.url),
                "kwargs": kwargs,
                "headers": request.headers,
                "timeout": request.extensions["timeout"],
                "follow_redirects": client.follow_redirects,
            }
        )
        raise _Stop

    monkeypatch.setattr(import_ui.httpx2.Client, "send", fake_send)
    # archive.org -> public IP (an actual Internet Archive address).
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo("207.241.224.2"))
    return calls, _Stop


@pytest.mark.parametrize(
    "identifier",
    [
        "http://127.0.0.1:8080/x:0",
        "http://localhost/admin:0",
        "http://169.254.169.254/latest/meta-data/:0",
        "http://metadata.google.internal/computeMetadata/v1/:0",
        "http://10.0.0.5/secret:0",
        "http://192.168.1.1/x:0",
        "file:///etc/passwd:0",
        "https://archive.org.evil.com/download/x.mrc:0",
        "https://evil.com/download/x.mrc?host=archive.org:0",
    ],
)
def test_raw_marc_rejects_ssrf_targets(marc_get, identifier):
    calls, _Stop = marc_get
    with pytest.raises(ValueError, match="Unsupported MARC record URL"):
        RawMarcMetadataProvider().do_import(identifier, save=False)
    # The outbound request must never be attempted for a disallowed target.
    assert calls == []


@pytest.mark.parametrize(
    "identifier",
    [
        # Validator/HTTP-client parser differential: a
        # backslash in the authority makes urllib.parse.urlsplit (the guard) read
        # host=archive.org while urllib3 (which some HTTP clients use) reads a
        # DIFFERENT host. Reject backslashes outright so no parser gap can put
        # the allowlist on one host while another is dialed.
        "https://evil.com\\@archive.org/x.mrc:0",
        # Same differential, reversed: urlsplit sees evil.com, urllib3 sees
        # archive.org. The host the guard checks must equal the host dialed.
        "https://archive.org\\@evil.com/x.mrc:0",
    ],
)
def test_raw_marc_rejects_parser_differential(marc_get, identifier):
    """The guard parses the host with urllib.parse and requires httpx2.URL to agree;
    a URL the two parsers read differently must be refused before any outbound
    request, or the allowlist is validated against a host that is never connected
    to. archive.org resolves public here, so only the parser gap is under test."""
    calls, _Stop = marc_get
    with pytest.raises(ValueError, match="Unsupported MARC record URL"):
        RawMarcMetadataProvider().do_import(identifier, save=False)
    # No request may be attempted; the backslash host must never be dialed.
    assert calls == []


def test_raw_marc_rejects_host_resolving_to_private_ip(monkeypatch):
    """Even an allowlisted host is refused if DNS points it at an internal
    address (DNS-rebinding defense)."""
    calls: list[str] = []
    monkeypatch.setattr(import_ui.httpx2.Client, "send", lambda client, request, **kw: calls.append(str(request.url)))
    # archive.org passes the host allowlist but resolves to a private address.
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo("10.0.0.5"))
    with pytest.raises(ValueError, match="Unsupported MARC record URL"):
        RawMarcMetadataProvider().do_import("https://archive.org/download/x.mrc:0", save=False)
    assert calls == []


def test_raw_marc_allows_archive_org_download(marc_get):
    """A legitimate archive.org download URL passes validation and the provider
    proceeds to fetch it — with the SSRF hardening (timeout, no auto-redirects)."""
    calls, _Stop = marc_get
    identifier = "https://archive.org/download/harvard_bib/20220215_007.bib.mrc:35217689"
    with pytest.raises(_Stop):
        RawMarcMetadataProvider().do_import(identifier, save=False)
    assert len(calls) == 1
    assert calls[0]["url"] == "https://archive.org/download/harvard_bib/20220215_007.bib.mrc"
    assert calls[0]["headers"]["Range"] == "bytes=35217689-"
    assert calls[0]["timeout"]["read"] == import_ui.MARC_FETCH_TIMEOUT
    assert calls[0]["kwargs"]["stream"] is True
    assert calls[0]["follow_redirects"] is False


def test_raw_marc_error_does_not_leak_upstream_status(monkeypatch):
    """A non-206 upstream response must not echo the status code or URL back to
    the caller (that would be a blind-SSRF oracle)."""
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo("207.241.224.2"))

    def fake_send(client, request, **kwargs):
        return httpx2.Response(500, request=request)

    monkeypatch.setattr(import_ui.httpx2.Client, "send", fake_send)
    with pytest.raises(ValueError, match="Failed to fetch MARC record") as exc_info:
        RawMarcMetadataProvider().do_import("https://archive.org/download/x.mrc:0", save=False)
    message = str(exc_info.value)
    assert "500" not in message
    assert "archive.org" not in message


class _Chunks(httpx2.SyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    def __iter__(self):
        return iter(self.chunks)


def _marc_bytes(title: str = "Test") -> bytes:
    body = b"nam a2200000 a 4500" + b"001 0025\x1e" + b"\x1e\n"  # codespell:ignore nam
    return f"{len(body) + 5:05d}".encode() + body


@pytest.fixture
def marc_transport(monkeypatch):
    """Real httpx2 streaming transport with public DNS and MARC parsing stubbed."""
    requests_seen: list[httpx2.Request] = []
    responses: list[httpx2.Response] = []

    def install(handler):
        def wrapped(request: httpx2.Request) -> httpx2.Response:
            requests_seen.append(request)
            response = handler(request, len(requests_seen))
            responses.append(response)
            return response

        real_client = import_ui.httpx2.Client
        monkeypatch.setattr(import_ui.httpx2, "Client", lambda **kwargs: real_client(transport=httpx2.MockTransport(wrapped), **kwargs))
        monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo("207.241.224.2"))
        monkeypatch.setattr(import_ui, "read_edition", lambda marc_record: {"title": "Test"})

    install.data = (requests_seen, responses)
    return install


def test_raw_marc_streams_chunked_compressed_response_and_closes(marc_transport, monkeypatch):
    data = _marc_bytes()
    compressed = gzip.compress(data)
    consumed: list[int] = []

    class TrackedStream(httpx2.SyncByteStream):
        def __iter__(self):
            for start in range(0, len(compressed), 7):
                chunk = compressed[start : start + 7]
                consumed.append(len(chunk))
                yield chunk

    marc_transport(lambda request, n: httpx2.Response(206, stream=TrackedStream(), headers={"Content-Encoding": "gzip"}))
    loaded = {}
    monkeypatch.setattr(import_ui.add_book, "load", lambda rec, **kw: loaded.update(rec) or {"success": True})

    assert RawMarcMetadataProvider().do_import("https://archive.org/download/x.mrc:35217689", save=False) == {"success": True}
    assert loaded["title"] == "Test"
    assert loaded["source_records"] == [f"marc:https://archive.org/download/x.mrc:35217689:{len(data)}"]
    assert len(consumed) > 1
    requests_seen, responses = marc_transport.data
    assert requests_seen[0].headers["Range"] == "bytes=35217689-"
    assert all(r.is_closed for r in responses)


def test_raw_marc_revalidates_redirect_destination(marc_transport, monkeypatch):
    data = _marc_bytes()

    def handler(request, n):
        if n == 1:
            return httpx2.Response(302, headers={"Location": "https://ia800.us.archive.org/download/x.mrc"})
        return httpx2.Response(206, stream=_Chunks([data[:10], data[10:]]))

    marc_transport(handler)
    monkeypatch.setattr(import_ui.add_book, "load", lambda rec, **kw: {"success": True})
    assert RawMarcMetadataProvider().do_import("https://archive.org/download/x.mrc:0", save=False) == {"success": True}
    requests_seen, responses = marc_transport.data
    assert [str(r.url) for r in requests_seen] == ["https://archive.org/download/x.mrc", "https://ia800.us.archive.org/download/x.mrc"]
    assert all(r.is_closed for r in responses)


@pytest.mark.parametrize("location", ["http://127.0.0.1/secret", "https://evil.com/x.mrc"])
def test_raw_marc_rejects_unsafe_redirect(marc_transport, location):
    marc_transport(lambda request, n: httpx2.Response(302, headers={"Location": location}))
    with pytest.raises(ValueError, match="Unsupported MARC record URL"):
        RawMarcMetadataProvider().do_import("https://archive.org/download/x.mrc:0", save=False)
    requests_seen, responses = marc_transport.data
    assert len(requests_seen) == 1
    assert responses[0].is_closed


def test_raw_marc_stops_at_redirect_limit(marc_transport):
    marc_transport(lambda request, n: httpx2.Response(302, headers={"Location": "https://archive.org/download/x.mrc"}))
    with pytest.raises(ValueError, match="Failed to fetch MARC record"):
        RawMarcMetadataProvider().do_import("https://archive.org/download/x.mrc:0", save=False)
    requests_seen, responses = marc_transport.data
    assert len(requests_seen) == import_ui.MARC_MAX_REDIRECTS + 1
    assert all(r.is_closed for r in responses)


def test_raw_marc_interrupted_stream_raises_and_closes(marc_transport):
    marc_transport(lambda request, n: httpx2.Response(206, stream=_Chunks([_marc_bytes()[:12]])))
    with pytest.raises(ValueError, match="Invalid MARC record data"):
        RawMarcMetadataProvider().do_import("https://archive.org/download/x.mrc:0", save=False)
    _, responses = marc_transport.data
    assert responses[0].is_closed


def test_raw_marc_transport_timeout_propagates(marc_transport):
    def handler(request, n):
        raise httpx2.ReadTimeout("timed out")

    marc_transport(handler)
    with pytest.raises(httpx2.ReadTimeout):
        RawMarcMetadataProvider().do_import("https://archive.org/download/x.mrc:0", save=False)
