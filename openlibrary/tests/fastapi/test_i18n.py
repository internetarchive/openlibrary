from __future__ import annotations

from unittest.mock import patch

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from openlibrary.asgi_app import setup_i18n
from openlibrary.plugins.worksearch.code import _prepare_solr_query_params
from openlibrary.plugins.worksearch.schemes.works import WorkSearchScheme
from openlibrary.utils.request_context import get_preferred_lang, get_request_lang, set_context_from_fastapi


def _make_client() -> TestClient:
    app = FastAPI()
    setup_i18n(app)

    @app.get("/lang")
    async def get_lang(request: Request) -> dict[str, str | None]:
        return {"lang": request.state.lang, "preferred_lang": request.state.preferred_lang}

    return TestClient(app)


def test_accept_language_negotiates_ui_and_preserves_preferred_lang() -> None:
    client = _make_client()

    resp = client.get("/lang", headers={"Accept-Language": "eo, fr;q=0.9, en;q=0.8"})
    assert resp.json() == {"lang": "fr", "preferred_lang": "eo"}

    resp = client.get("/lang", headers={"Accept-Language": "pt-BR,pt;q=0.9,es-419;q=0.8,en;q=0.7"})
    assert resp.json() == {"lang": "pt", "preferred_lang": "pt"}

    resp = client.get("/lang", headers={"Accept-Language": "el-GR,el;q=0.9,en;q=0.8"})
    assert resp.json() == {"lang": "en", "preferred_lang": "el"}

    resp = client.get("/lang", headers={"Accept-Language": "fil-PH, en;q=0.8"})
    assert resp.json() == {"lang": "tl", "preferred_lang": "tl"}

    resp = client.get("/lang", headers={"Accept-Language": "xx-YY"})
    assert resp.json() == {"lang": "en", "preferred_lang": "xx"}


def test_query_and_cookie_override_accept_language() -> None:
    client = _make_client()

    resp = client.get("/lang?lang=de", headers={"Accept-Language": "el-GR,el;q=0.9,en;q=0.8"})
    assert resp.json() == {"lang": "de", "preferred_lang": "de"}

    resp = client.get("/lang", headers={"Cookie": "HTTP_LANG=es", "Accept-Language": "el-GR,el;q=0.9,en;q=0.8"})
    assert resp.json() == {"lang": "es", "preferred_lang": "es"}


def test_missing_accept_language_leaves_lang_none() -> None:
    client = _make_client()

    resp = client.get("/lang")
    assert resp.json() == {"lang": None, "preferred_lang": None}


def test_untranslated_first_language_gets_english_ui_and_boosts_preferred_editions() -> None:
    """el-GR,el;q=0.9,en;q=0.8 negotiates an English UI while search still boosts Greek editions."""
    app = FastAPI()

    @app.middleware("http")
    async def set_context(request: Request, call_next):
        set_context_from_fastapi(request)
        return await call_next(request)

    setup_i18n(app)

    @app.get("/search-check")
    async def search_check(request: Request) -> dict[str, object]:
        scheme = WorkSearchScheme()
        solr_params, _ = _prepare_solr_query_params(scheme, {"q": "1984"}, fields=["key", "editions"], facet=False)
        params = dict(solr_params)
        return {
            "ui_lang": get_request_lang(),
            "preferred_lang": get_preferred_lang(),
            "scheme_lang": scheme.lang,
            "editions_q": params.get("editions.q", ""),
        }

    client = TestClient(app)
    with patch("openlibrary.plugins.worksearch.schemes.works.convert_iso_to_marc", side_effect={"el": "gre", "en": "eng"}.get):
        resp = client.get("/search-check", headers={"Accept-Language": "el-GR,el;q=0.9,en;q=0.8"})

    data = resp.json()
    assert data["ui_lang"] == "en"
    assert data["preferred_lang"] == "el"
    assert data["scheme_lang"] == "el"
    assert "language:gre^40" in data["editions_q"]


def test_search_json_passes_preferred_lang_not_ui_lang(fastapi_client, mock_work_search_async) -> None:
    resp = fastapi_client.get("/search.json?q=1984", headers={"Accept-Language": "el-GR,el;q=0.9,en;q=0.8"})
    assert resp.status_code == 200
    assert mock_work_search_async.call_args.kwargs["lang"] == "el"
