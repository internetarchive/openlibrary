"""CORS for archive.org's cross-origin request to the JSON login endpoint."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import Request, Response
from starlette.datastructures import MutableHeaders

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

LOGIN_JSON_PATH = "/account/login.json"

# Kept in sync with CORSProcessor.add_cors_headers for auth_provider=archive.
ARCHIVE_LOGIN_CORS_HEADERS = {
    "Access-Control-Allow-Credentials": "true",
    "Access-Control-Allow-Origin": "https://archive.org",
    "Access-Control-Allow-Method": "OPTIONS, POST",
    "Access-Control-Max-Age": "86400",
}


class ArchiveLoginCorsMiddleware:
    """Add CORSProcessor's archive.org headers to the JSON login endpoint.

    archive.org sends credentials cross-origin, which the app-wide
    CORSMiddleware can't allow alongside ``allow_origins=["*"]``. This
    middleware also has to sit outside CORSMiddleware so it can answer the
    preflight, which CORSMiddleware refuses because it only allows GET and
    OPTIONS.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] != LOGIN_JSON_PATH:
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive=receive)
        if request.query_params.get("auth_provider") != "archive":
            await self.app(scope, receive, send)
            return

        if request.method == "OPTIONS":
            await Response(status_code=200, headers=ARCHIVE_LOGIN_CORS_HEADERS)(scope, receive, send)
            return

        async def send_with_cors(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(ARCHIVE_LOGIN_CORS_HEADERS)
            await send(message)

        await self.app(scope, receive, send_with_cors)
