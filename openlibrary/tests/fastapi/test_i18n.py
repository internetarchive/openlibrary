from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from openlibrary.asgi_app import setup_i18n


def _make_client() -> TestClient:
    app = FastAPI()
    setup_i18n(app)

    @app.get("/lang")
    async def get_lang(request: Request) -> dict[str, str | None]:
        return {"lang": request.state.lang}

    return TestClient(app)


def test_accept_language_negotiates_supported_locale() -> None:
    client = _make_client()

    resp = client.get("/lang", headers={"Accept-Language": "eo, fr;q=0.9, en;q=0.8"})
    assert resp.json() == {"lang": "fr"}

    resp = client.get("/lang", headers={"Accept-Language": "pt-BR,pt;q=0.9,es-419;q=0.8,en;q=0.7"})
    assert resp.json() == {"lang": "pt"}

    resp = client.get("/lang", headers={"Accept-Language": "xx-YY"})
    assert resp.json() == {"lang": "en"}


def test_query_and_cookie_override_accept_language() -> None:
    client = _make_client()

    resp = client.get("/lang?lang=de", headers={"Accept-Language": "fr"})
    assert resp.json() == {"lang": "de"}

    resp = client.get("/lang", headers={"Cookie": "HTTP_LANG=es", "Accept-Language": "fr"})
    assert resp.json() == {"lang": "es"}


def test_missing_accept_language_leaves_lang_none() -> None:
    client = _make_client()

    resp = client.get("/lang")
    assert resp.json() == {"lang": None}
