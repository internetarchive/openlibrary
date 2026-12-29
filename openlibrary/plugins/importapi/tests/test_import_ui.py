import json
import socket
from pathlib import Path
from unittest.mock import MagicMock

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


@pytest.mark.parametrize("provider", [*import_ui.metadata_provider_factory.metadata_providers.values(), RawMarcMetadataProvider()], ids=lambda p: p.id_name)
def test_provider_names_are_translated(provider, monkeypatch):
    monkeypatch.setattr(import_ui, "_", lambda text: f"[{text}]")
    assert provider.display_name() == f"[{provider.full_name}]"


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
    """Record every outbound requests.get the MARC provider makes, with archive.org
    resolving to a public IP so the host allowlist is what is under test (not the
    runner's DNS)."""
    calls: list[dict] = []

    class _Stop(Exception):
        """Raised by the stub to stop do_import right after the fetch, so the
        test asserts on the request made rather than on MARC parsing."""

    def fake_get(url, **kwargs):
        calls.append({"url": url, "kwargs": kwargs})
        raise _Stop

    monkeypatch.setattr(import_ui.requests, "get", fake_get)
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
        # host=archive.org while urllib3 (what requests dials) reads a DIFFERENT
        # host. urllib3 2.8.0 splits the authority at '\'; the attacker owns that
        # host's DNS, so this would reach any internal/metadata address.
        "https://evil.com\\@archive.org/x.mrc:0",
        # Same differential, reversed: urlsplit sees evil.com, urllib3 sees
        # archive.org. The host the guard checks must equal the host dialed.
        "https://archive.org\\@evil.com/x.mrc:0",
    ],
)
def test_raw_marc_rejects_parser_differential(marc_get, identifier):
    """The guard parses the host with urllib.parse but requests dials with urllib3;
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
    monkeypatch.setattr(import_ui.requests, "get", lambda url, **kw: calls.append(url))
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
    assert calls[0]["kwargs"]["timeout"] == import_ui.MARC_FETCH_TIMEOUT
    assert calls[0]["kwargs"]["allow_redirects"] is False


def test_raw_marc_error_does_not_leak_upstream_status(monkeypatch):
    """A non-206 upstream response must not echo the status code or URL back to
    the caller (that would be a blind-SSRF oracle)."""
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo("207.241.224.2"))
    response = MagicMock()
    response.status_code = 500
    response.is_redirect = False
    monkeypatch.setattr(import_ui.requests, "get", lambda url, **kw: response)
    with pytest.raises(ValueError, match="Failed to fetch MARC record") as exc_info:
        RawMarcMetadataProvider().do_import("https://archive.org/download/x.mrc:0", save=False)
    message = str(exc_info.value)
    assert "500" not in message
    assert "archive.org" not in message
