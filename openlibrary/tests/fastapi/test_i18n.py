from __future__ import annotations

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from openlibrary import asgi_app
from openlibrary.plugins.worksearch.schemes.works import WorkSearchScheme


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("", []),
        ("pt-BR,pt;q=0.9,es-419;q=0.8", ["pt", "pt", "es"]),
        ("fr;q=0.5, ES ; q=0.9", ["es", "fr"]),
        ("zh-Hant-TW, fil-PH", ["zh", "tl"]),
        ("*, fr;q=0, de;q=1.2.3, it;q=nan, ../../etc, en", ["en"]),
    ],
)
def test_parse_accept_language(header, expected):
    assert asgi_app.parse_accept_language(header) == expected


@pytest.mark.parametrize(
    ("url", "headers", "lang", "preferred_lang"),
    [
        ("/", {"Accept-Language": "el-GR,el;q=0.9,fr;q=0.8,en;q=0.7"}, "fr", "el"),
        ("/", {"Accept-Language": "el,en;q=0.8,fr;q=0.7"}, "en", "el"),
        ("/", {"Accept-Language": "el"}, None, "el"),
        ("/", {}, None, None),
        ("/", {"Accept-Language": "el", "Cookie": "HTTP_LANG=es"}, "es", "es"),
        ("/?lang=de", {"Accept-Language": "el", "Cookie": "HTTP_LANG=es"}, "de", "de"),
    ],
)
def test_interface_and_preferred_language(monkeypatch, url, headers, lang, preferred_lang):
    monkeypatch.setattr(asgi_app, "load_translations", lambda code: code == "fr")
    app = FastAPI()
    asgi_app.setup_i18n(app)

    @app.get("/")
    async def langs(request: Request):
        return [request.state.lang, request.state.preferred_lang]

    assert TestClient(app).get(url, headers=headers).json() == [lang, preferred_lang]


def test_search_uses_the_preferred_language(fastapi_client, mock_work_search_async, request_context_fixture):
    fastapi_client.get("/search.json?q=1984", headers={"Accept-Language": "el,en;q=0.8"})
    assert mock_work_search_async.call_args.kwargs["lang"] == "el"

    request_context_fixture(lang="en", preferred_lang="el")
    assert WorkSearchScheme().lang == "el"
