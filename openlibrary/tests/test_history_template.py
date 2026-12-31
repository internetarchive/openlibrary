from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
import web
from bs4 import BeautifulSoup

from openlibrary.plugins.openlibrary.code import changequery


@pytest.mark.parametrize(
    ("request_path", "page_key"),
    [
        ("/volunteer", "/volunteer.en"),
        ("/volunteer", "/volunteer.es"),
        ("/faq", "/faq"),
    ],
)
def test_history_link_matches_revision_document(monkeypatch, request_path, page_key):
    monkeypatch.setitem(web.ctx, "path", request_path)
    monkeypatch.setitem(web.ctx, "readable_path", request_path)
    revision = SimpleNamespace(key=page_key, revision=2, created="today", author=None, ip=None)
    history = SimpleNamespace(recent=[revision], initial=[])
    page = SimpleNamespace(key=page_key, url=None, get_history_preview=lambda: history)

    path = Path(__file__).parents[1] / "templates" / "lib" / "history.html"
    render = web.template.Template(
        path.read_text(encoding="utf-8"),
        filename=str(path),
        globals={
            "_": lambda text, *args, **kwargs: text % (args or kwargs),
            "changequery": partial(changequery, query={}),
            "ctx": SimpleNamespace(user=None),
            "datestr": str,
            "render_template": lambda *args: "",
            "ungettext": lambda singular, plural, n, **kwargs: (singular if n == 1 else plural) % kwargs,
        },
    )
    html = BeautifulSoup(str(render(page)), "html.parser")

    history_link = html.select_one(".pageHistory__list .link a")
    assert history_link.get_text(strip=True) == "2 revisions"
    assert history_link["href"] == f"{page_key}?m=history"
    assert html.select_one(".history .timestamp a")["href"] == f"{page_key}?v=2"
