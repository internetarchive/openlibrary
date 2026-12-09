from __future__ import annotations

import base64
import re
from typing import Annotated
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Path
from fastapi.responses import Response, StreamingResponse

from infogami import config
from openlibrary.core import cache, snippets
from openlibrary.fastapi.shared.nonblocking import nonblocking
from openlibrary.utils import server_timing
from openlibrary.utils.async_utils import cache_per_event_loop

router = APIRouter()

# One client per event loop, shared by both proxies. Creating an httpx.AsyncClient
# builds a new TLS context (loading the CA bundle) synchronously, which held the
# event loop on every request, and each new client also opened a new connection.
get_async_session = cache_per_event_loop(lambda: httpx.AsyncClient(transport=server_timing.TimedTransport("cdn")))

ALLOWED_FILES = frozenset({"donate.js", "athena.js"})
UPSTREAM_BASE = "https://archive.org/includes/"
UPSTREAM_TIMEOUT = 10.0
CACHE_MAX_AGE = 86400

# Graphite lives inside the Internet Archive's network and is unreachable from
# the public internet, so the browser must never load it directly (see
# internetarchive/openlibrary#12823). We fetch the charts server-side instead
# and cache the result, so a Graphite outage surfaces as a quick 502 rather
# than a request that hangs in the visitor's browser.
#
# Reuse the config-driven host that the admin graphs already read
# (plugins/admin/graphs.py), keeping the historical value as the default.
GRAPHITE_BASE_URL = config.get("graphite_base_url") or "http://graphite.us.archive.org"
GRAPHITE_RENDER_URL = f"{GRAPHITE_BASE_URL.rstrip('/')}/render"
GRAPHITE_TIMEOUT = 5.0
GRAPHITE_CACHE_SECONDS = 300

# Allowlist of named charts, each pinned to a fixed upstream query. The client
# only ever supplies the name, never Graphite parameters, so this cannot be
# abused as an open proxy or an SSRF vector into the internal network.
GRAPHS: dict[str, dict[str, str]] = {
    "unique-visitors": {
        "min": "0",
        "template": "plain",
        "lineMode": "staircase",
        "areaMode": "stacked",
        "areaAlpha": "0.5",
        "yAxisSide": "right",
        "title": "openlibrary   Unique IPs per day   (uip_openlibrary)",
        "hideLegend": "true",
        "target": 'cactiStyle(alias(summarize(sumSeries(group(stats.uniqueips.openlibrary)),"1day"),"openlibrary   Unique IPs per day   (uip_openlibrary)"))',
        "colorList": "00ff00",
        "height": "200",
        "width": "900",
        "from": "-60days",
    },
    "borrows-3-months": {
        "target": 'hitcount(stats.ol.loans.bookreader,"1d")',
        "from": "-3months",
        "tz": "UTC",
        "width": "900",
    },
    "borrows-2-years": {
        "target": 'hitcount(stats.ol.loans.bookreader,"1d")',
        "from": "-24months",
        "tz": "UTC",
        "width": "900",
    },
}


async def _fetch_graphite_graph(params: dict[str, str]) -> str | None:
    """Fetch one Graphite chart as a base64 PNG, or None on failure.

    Returning None (instead of raising) lets ``singleflight_cache`` cache the
    failure too, so an outage doesn't trigger a fresh upstream fetch per request.
    """
    try:
        upstream = await get_async_session().get(GRAPHITE_RENDER_URL, params=params, timeout=GRAPHITE_TIMEOUT, extensions={"server_timing": "graphite"})
        upstream.raise_for_status()  # upstream 4xx/5xx → 502 (upstream problem)
    except httpx.HTTPStatusError, httpx.RequestError:
        return None
    return base64.b64encode(upstream.content).decode("ascii")


@router.get("/cdn/graphite/{name}")
async def graphite_graph(name: Annotated[str, Path()]) -> Response:
    """Proxy and cache a Graphite chart for the /stats page."""
    if name not in GRAPHS:
        raise HTTPException(status_code=404)

    encoded = await cache.singleflight_cache(
        f"cdn.graphite.{name}",
        lambda: _fetch_graphite_graph(GRAPHS[name]),
        ttl=GRAPHITE_CACHE_SECONDS,
    )
    if encoded is None:
        raise HTTPException(status_code=502, detail="Upstream fetch failed")

    return Response(
        content=base64.b64decode(encoded),
        media_type="image/png",
        headers={"Cache-Control": f"public, max-age={GRAPHITE_CACHE_SECONDS}"},
    )


def parse_snippet_image_url(annotation: dict) -> str | None:
    """The archive.org page image for a snippet's /details/ URL, highlighted
    with its text, or None if it isn't an archive.org page.

    Annotations are user-submitted and drive server-side fetches, so only
    archive.org URLs are accepted, and the image is always fetched from
    archive.org itself whichever host the snippet was made on. Both path
    segments must start alphanumeric and contain no ``%``, so no dot segment
    (literal or encoded) can steer the fetch to another archive.org path.
    """
    parts = urlsplit(annotation.get("annotation") or annotation.get("uri") or "")
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not (host == "archive.org" or host.endswith(".archive.org")):
        return None
    segment = r"([A-Za-z0-9][A-Za-z0-9._-]*)"
    if not (match := re.match(rf"/details/{segment}/page/{segment}(?:/|$)", parts.path)):
        return None
    url = f"https://archive.org/download/{match[1]}/page/{match[2]}"
    if text := parse_qs(parts.query).get("text"):
        url += "?" + urlencode({"text": text[0]})
    return url


SNIPPET_IMAGE_URLS_CACHE_KEY = "cdn.snippets.image_urls"


async def fetch_snippet_image_urls() -> dict[str, str] | None:
    """Map each snippet's id to its image URL, or None on failure.

    The ids are strings because the cache stores the map as JSON.
    """
    annotations = await snippets.list_snippets()
    if annotations is None:
        return None
    return {str(a["id"]): url for a in annotations if (url := parse_snippet_image_url(a))}


@router.get("/cdn/snippets/{annotation_id}")
async def stream_snippet_image(annotation_id: Annotated[int, Path()]) -> Response:
    """Stream the page image of the snippet with this annotation id."""
    # iannotate has no lookup by id, so the whole list is fetched and cached briefly.
    urls = await cache.singleflight_cache(SNIPPET_IMAGE_URLS_CACHE_KEY, fetch_snippet_image_urls, ttl=60)
    if urls is None:
        raise HTTPException(status_code=502, detail="Snippet list fetch failed")
    if (url := urls.get(str(annotation_id))) is None:
        raise HTTPException(status_code=404)

    client = get_async_session()
    try:
        # archive.org's /download/ redirects to the item's data server.
        upstream = await client.send(
            client.build_request("GET", url, timeout=10.0, extensions={"server_timing": "ia-snippet-image"}), stream=True, follow_redirects=True
        )
    except httpx.RequestError:
        raise HTTPException(status_code=502, detail="Image fetch failed")
    media_type = upstream.headers.get("content-type", "").split(";")[0].strip().lower()
    # Raster only: an SVG served from our origin could run script.
    if upstream.status_code != 200 or media_type not in {"image/jpeg", "image/png", "image/gif", "image/webp"}:
        await upstream.aclose()
        raise HTTPException(
            status_code=502,
            detail=f"Image fetch failed: upstream returned {upstream.status_code} {media_type or 'no content type'}",
        )

    async def stream_body():
        try:
            async for chunk in upstream.aiter_bytes():
                yield chunk
        finally:
            await upstream.aclose()

    return StreamingResponse(
        stream_body(),
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff"},
    )


@nonblocking
@router.get("/cdn/archive.org/{filename}")
async def ia_js_cdn(filename: Annotated[str, Path()]) -> Response:
    """Proxy Internet Archive JS files."""
    if filename not in ALLOWED_FILES:
        raise HTTPException(status_code=404)

    try:
        upstream = await get_async_session().get(UPSTREAM_BASE + filename, timeout=UPSTREAM_TIMEOUT, extensions={"server_timing": "ia-includes"})
        upstream.raise_for_status()  # upstream 4xx/5xx → 502 (intentional: upstream problem)
    except httpx.HTTPStatusError, httpx.RequestError:
        # HTTPStatusError: upstream returned 4xx/5xx (including 404 — upstream problem, not bad path)
        # RequestError:    network failure — timeout, DNS error, connection refused
        raise HTTPException(status_code=502, detail="Upstream fetch failed")

    return Response(
        content=upstream.content,  # raw bytes — faithful proxy, avoids charset issues
        media_type="text/javascript",
        headers={"Cache-Control": f"max-age={CACHE_MAX_AGE}"},
    )
