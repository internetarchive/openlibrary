"""Serves files from object storage. Only the paths routed here are reachable, not whole buckets.

nginx caches what's under /static/ and drops its cookies, so files that check who is asking, or are too big for that cache, go under /files/.
"""

import re
from datetime import timedelta
from functools import cache
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from obstore.exceptions import GenericError
from obstore.store import ObjectStore, from_url
from pydantic import SecretStr  # noqa: TC002
from starlette.types import ASGIApp, Receive, Scope, Send  # noqa: TC002

from openlibrary.fastapi.auth import require_librarian
from openlibrary.settings import get_settings

if TYPE_CHECKING:
    from obstore import GetOptions

router = APIRouter()

# OPTIONS is listed so that the gateway, which routes by method, sends other sites' preflight requests here rather than to web.py.
FILE_METHODS = ["GET", "HEAD", "OPTIONS"]


@cache
def get_store(url: str, access_key_id: SecretStr | None = None, secret_access_key: SecretStr | None = None) -> ObjectStore:
    """One store per URL, so its connections are reused. S3 takes its endpoint, and any keys not given here, from the AWS_* env vars."""
    keys: dict[str, Any] = {}
    if access_key_id and secret_access_key:
        keys = {"access_key_id": access_key_id.get_secret_value(), "secret_access_key": secret_access_key.get_secret_value()}
    return from_url(
        url,
        **keys,
        # "timeout" covers the whole download, at whatever speed the client reads it. allow_http: inside the cluster Ceph is plain HTTP.
        client_options={"connect_timeout": timedelta(seconds=5), "timeout": timedelta(hours=1), "allow_http": True},
        # The defaults retry for minutes, far longer than a request should wait.
        retry_config={"max_retries": 2, "retry_timeout": timedelta(seconds=15)},
    )


async def serve_file(request: Request, url: str | None, key: str, media_type: str, cache_control: str, *keys: SecretStr | None) -> Response:
    """:param url: the store's s3:// or file:// URL, or None if it isn't configured"""
    if not url:
        raise HTTPException(status_code=404)
    store = get_store(url, *keys)
    head = request.method != "GET"
    options: GetOptions = {"head": head}
    # Several ranges at once, or any If-Range, get the whole file, which HTTP allows.
    if not head and "if-range" not in request.headers and (match := re.fullmatch(r"bytes=(\d*)-(\d*)", request.headers.get("range", ""))):
        first, last = match.groups()
        if first:
            options["range"] = (int(first), int(last) + 1) if last else {"offset": int(first)}
        elif last:
            options["range"] = {"suffix": int(last)}
    try:
        result = await store.get_async(key, options=options)
    except FileNotFoundError:
        raise HTTPException(status_code=404) from None
    except GenericError:
        # The error doesn't say why, so check whether the range was one the file can't satisfy.
        if "range" not in options:
            raise
        size = (await store.head_async(key))["size"]
        first_byte, stop = (int(first), int(last) + 1 if last else size) if first else (0, size)
        if first_byte < min(stop, size):
            raise
        raise HTTPException(status_code=416, headers={"Content-Range": f"bytes */{size}"}) from None

    size = result.meta["size"]
    headers = {"Cache-Control": cache_control, "Accept-Ranges": "bytes", "ETag": result.meta["e_tag"] or "", "Content-Length": str(size)}
    if head:
        return Response(media_type=media_type, headers=headers)
    if "range" in options:
        start, end = result.range
        headers |= {"Content-Range": f"bytes {start}-{end - 1}/{size}", "Content-Length": str(end - start)}
    chunks = (bytes(chunk) async for chunk in result.stream(min_chunk_size=1024 * 1024))
    return StreamingResponse(chunks, status_code=206 if "range" in options else 200, media_type=media_type, headers=headers)


# Where the monthly dumps workflow's publish-sitemaps step copies the sitemap files
@router.api_route("/static/sitemaps/{filename}", methods=FILE_METHODS, include_in_schema=False)
async def sitemap(request: Request, filename: Annotated[str, Path(pattern=r"^(siteindex|sitemap_(authors|works)_\d+)\.xml\.gz$")]) -> Response:
    return await serve_file(request, get_settings().files_url, f"sitemaps/current/{filename}", "application/gzip", "public, max-age=3600")


class TrendingCORSMiddleware(CORSMiddleware):
    """Lets pages on testing.openlibrary.org read the trending data with the librarian's openlibrary.org login cookie.

    Only these paths, because testing runs unmerged code.
    """

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(
            app,
            allow_origins=["https://testing.openlibrary.org"],
            allow_credentials=True,
            allow_methods=["GET", "HEAD"],
            allow_headers=["Range"],
            expose_headers=["Accept-Ranges", "Content-Range", "ETag"],
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        handle = super().__call__ if scope.get("path", "").startswith("/files/pageviews/") else self.app
        await handle(scope, receive, send)


# Written by scripts/drain_pageviews.py
@router.api_route("/files/pageviews/{name:path}.parquet", methods=FILE_METHODS, include_in_schema=False, dependencies=[Depends(require_librarian)])
async def page_views(
    request: Request, name: Annotated[str, Path(pattern=r"^(hourly/\d{4}-\d{2}-\d{2}/\d{2}|daily/\d{4}-\d{2}-\d{2}|monthly/\d{4}-\d{2})$")]
) -> Response:
    settings = get_settings()
    keys = settings.pageviews_access_key_id, settings.pageviews_secret_access_key
    return await serve_file(request, settings.pageviews_url, f"{name}.parquet", "application/vnd.apache.parquet", "private, max-age=3600", *keys)


# A temporary comparison of Ceph with archive.org. The paths after search-test/ are the archive.org item's.
@router.api_route("/files/search-test/{folder}/{name}.parquet", methods=FILE_METHODS, include_in_schema=False)
async def search_test(request: Request, folder: Literal["authors", "books"], name: Annotated[str, Path(pattern=r"^[a-z]+(-[a-z]+)?(-\d)?$")]) -> Response:
    settings = get_settings()
    keys = settings.search_test_access_key_id, settings.search_test_secret_access_key
    return await serve_file(request, settings.search_test_url, f"{folder}/{name}.parquet", "application/vnd.apache.parquet", "public, max-age=3600", *keys)
