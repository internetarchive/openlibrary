"""Tests for running web.py inside the FastAPI process (openlibrary/fastapi/webpy_in_process.py)."""

from __future__ import annotations

import pytest
import web
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from openlibrary.fastapi import webpy_in_process


class echo:
    def GET(self, path):
        web.setcookie("a", "1")
        web.setcookie("b", "2")
        return f"{path} {web.input().q}"

    def POST(self, path):
        i = web.input(file={})
        return f"{i.title} {len(i.file.file.read())}"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(webpy_in_process.delegate, "app", web.application(("/(.*)", echo), autoreload=False))
    monkeypatch.setattr(webpy_in_process.config, "middleware", [])
    app = FastAPI()

    @app.api_route("/{path:path}", methods=["GET", "POST"])
    async def fallback(request: Request):
        return await webpy_in_process.serve_webpy(request)

    return TestClient(app)


def test_get_keeps_unicode_and_every_cookie(client: TestClient):
    response = client.get("/café", params={"q": "✓"})
    assert response.text == "café ✓"
    assert [c.split(";")[0] for c in response.headers.get_list("set-cookie")] == ["a=1", "b=2"]
    assert response.headers["x-served-by"] == "web.py"


def test_post_multipart(client: TestClient):
    response = client.post("/upload", data={"title": "Tëst"}, files={"file": ("cover.png", b"\x00\xff" * 50_000, "image/png")})
    assert response.text == "Tëst 100000"
