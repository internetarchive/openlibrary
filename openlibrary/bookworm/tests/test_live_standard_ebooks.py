"""Opt-in LIVE test: one real authenticated request to Standard Ebooks.

This is NOT run in CI. It makes a single network request to the real Standard
Ebooks OPDS feed, which is auth-gated, so it only runs when a key is available
AND the operator opts in with ``RUN_LIVE_FEED_TESTS=1``.

    RUN_LIVE_FEED_TESTS=1 \\
    OL_STANDARD_EBOOKS_KEY=<key from olsystem openlibrary.yml> \\
    pytest openlibrary/bookworm/tests/test_live_standard_ebooks.py -q -s

SECURITY -- this file NEVER emits the secret. It must not print ``session.auth``,
request headers, the key, or a raw traceback. The only output is a safe summary:
HTTP status, number of publications staged, one id_strategy sample, and the cover
host. On failure it reports a sanitized reason (status + body length), never the
auth. Assertions are on the staged count and the id_strategy mapping, never on the
key value. The keyed run is Mek's alone; the no-key suite proves the rest.

Kept deliberately parallel to BookDash's live test (#14758): same ``live`` marker,
same ``RUN_LIVE_FEED_TESTS`` gate, single polite fetch.
"""

from __future__ import annotations

from urllib.parse import urlparse

import pytest
import requests

from openlibrary.bookworm import harvest
from openlibrary.bookworm.registry import FeedRegistry

# The real Session.request, captured at import time BEFORE the autouse
# ``no_requests`` fixture (openlibrary/conftest.py) monkeypatches it to raise.
# The ``allow_live_network`` fixture restores this for -- and only for -- the
# live test, leaving the network block intact for every other test.
_REAL_SESSION_REQUEST = requests.sessions.Session.request

# The feed definition, mirrored from cli.FEEDS["standard_ebooks"]. Built in
# memory so the live test needs no database -- it exercises the fetch + parse
# path only, and stages nothing.
SE_URL = "https://standardebooks.org/feeds/opds/all"
SE_DATA = {
    "id_strategy": "standard_ebooks",
    "cursor_style": "client",
    "auth": {"scheme": "http_basic", "username_from_config": "standard_ebooks_key"},
}

# Opt-in only. The shared conftest (openlibrary/bookworm/tests/conftest.py) owns
# the skip: it collects every ``live``-marked test but skips it unless
# RUN_LIVE_FEED_TESTS=1. We only mark here; we do NOT re-implement the skip.
pytestmark = pytest.mark.live


@pytest.fixture
def allow_live_network(monkeypatch):
    """Restore real HTTP for this one test, defeating the autouse network block.

    Non-autouse on purpose: only the test that requests it gets network, so the
    ``no_requests`` guard still protects the rest of the suite.
    """
    monkeypatch.setattr("requests.sessions.Session.request", _REAL_SESSION_REQUEST)


def _se_feed() -> FeedRegistry:
    return FeedRegistry(
        id=0,
        provider_name="standard_ebooks",
        feed_type="opds",
        url=SE_URL,
        last_updated=None,
        data=dict(SE_DATA),
    )


def test_live_standard_ebooks_authenticated_fetch_parses(capsys, allow_live_network):
    """One real authenticated fetch of /feeds/opds/all parses into SE records.

    Proves end to end against real data: auth is accepted (HTTP 200), the OPDS2
    payload parses, and records map to ``identifiers.standard_ebooks``. Emits only
    a sanitized summary -- never the key.
    """
    feed = _se_feed()

    # _session_for resolves the key by config-key NAME, falling back to
    # OL_STANDARD_EBOOKS_KEY for this local run, and fails closed if neither is
    # set. We never read the resolved value here.
    try:
        session = harvest._session_for(feed, None)
    except ValueError:
        # Message names the config KEY, not the value -- but re-raise sanitized
        # so no stack frame can surface anything unexpected.
        pytest.fail("No Standard Ebooks key available. Set OL_STANDARD_EBOOKS_KEY (from olsystem openlibrary.yml) to run this live test.")

    # Single polite request. We drive session.get directly (rather than the
    # crawl loop) so the whole ~1k-item catalogue is never paged through, and so
    # we fully control what is emitted on failure.
    resp = session.get(
        SE_URL,
        timeout=harvest.REQUEST_TIMEOUT,
        headers={"Accept": "application/opds+json"},
    )
    status = resp.status_code
    body_len = len(resp.content or b"")

    if status != 200:
        # Sanitized: status + body length only. NEVER the auth, headers, or body.
        pytest.fail(f"SE feed returned HTTP {status} (body {body_len} bytes)")

    try:
        page = resp.json()
    except ValueError:
        pytest.fail(f"SE feed returned a non-JSON body (HTTP {status}, {body_len} bytes)")

    publications = page.get("publications") or []
    parser_feed = feed.to_feed()

    records = []
    for raw in publications:
        record, _modified = harvest._parse_publication(raw, parser_feed, feed.provider_name)
        if record:
            records.append(record)

    # --- assertions: staged count + id_strategy mapping, never the key ---
    assert records, f"HTTP {status}: {len(publications)} publications fetched but none parsed into records"

    # Every staged SE record must carry its id under the standard_ebooks key
    # (= Solr id_standard_ebooks). This is the whole point of the id_strategy.
    for record in records:
        ids = record.get("identifiers") or {}
        assert ids.get("standard_ebooks"), f"record {record.get('title')!r} missing identifiers.standard_ebooks"

    # SECURITY (#14974): no acquisition/self href staged from the real feed may
    # carry embedded userinfo -- that would leak the SE key to every patron the
    # link is served to. Assert on urlparse().username (a boolean about the url),
    # NEVER by printing the href or the key value. We check both the flat `url`
    # and `source_url` and the raw `link` blob, since all three are persisted.
    for record in records:
        for acq in record.get("acquisitions") or []:
            for key in ("url", "source_url"):
                value = acq.get(key)
                if isinstance(value, str) and value:
                    assert urlparse(value).username is None, f"staged acquisition {key} carries embedded userinfo"
            blob = acq.get("link")
            if isinstance(blob, dict) and isinstance(blob.get("href"), str) and blob["href"]:
                assert urlparse(blob["href"]).username is None, "staged acquisition link.href carries embedded userinfo"

    sample_id = (records[0].get("identifiers") or {})["standard_ebooks"][0]
    cover = next((r["cover"] for r in records if r.get("cover")), None)
    cover_host = urlparse(cover).netloc if cover else "(no allowed cover on first page)"

    # Safe summary -- the only thing printed. Run with -s to see it.
    with capsys.disabled():
        print(
            "\n[live] Standard Ebooks OPDS2:\n"
            f"  HTTP status      : {status}\n"
            f"  publications     : {len(publications)}\n"
            f"  staged records   : {len(records)}\n"
            f"  id_strategy sample: standard_ebooks = {sample_id}\n"
            f"  cover host       : {cover_host}"
        )
