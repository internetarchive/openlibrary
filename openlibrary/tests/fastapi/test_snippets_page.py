"""`/snippets` HTML page on FastAPI.

It renders `snippets.html.jinja`, as does the web.py handler until production
routes GET /snippets to FastAPI. The shell around the page is tested in
`test_site_page.py`; these test the page's own body.
"""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from infogami.utils.context import context
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.user import ShellUser
from openlibrary.fastapi.snippets import pages
from openlibrary.plugins.openlibrary import code as openlibrary_code
from openlibrary.utils.request_context import RequestContextVars, req_context

COVERS = "https://covers.example"


@pytest.fixture(autouse=True)
def covers_host(monkeypatch):
    for module in ("openlibrary.fastapi.snippets", "openlibrary.plugins.openlibrary.code"):
        monkeypatch.setattr(f"{module}.get_coverstore_public_url", lambda: COVERS)


@pytest.fixture
def client(site_page_app) -> TestClient:
    return TestClient(site_page_app(pages))


@pytest.fixture
def english_request():
    """The template's gettext reads the language from the request context, which only a request sets."""
    token = req_context.set(RequestContextVars(None, None, "en", True, False))
    yield
    req_context.reset(token)


@pytest.fixture
def super_librarian(monkeypatch):
    user = ShellUser(
        key="/people/admin", created=None, ia_id=None, is_librarian=True, is_super_librarian=True, is_admin=True, open_merges_count=0, needs_review_count=0
    )
    monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", lambda: user)


def test_snippets_page_renders_the_empty_grid(client):
    response = client.get("/snippets")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    html = response.text
    assert "<title>Snippets | Open Library</title>" in html
    assert '<link href="/static/build/css/page-snippets.css"' in html
    assert html.count("<h1>Snippets</h1>") == 1
    assert f'data-covers-host="{COVERS}"' in html
    # snippets.js replaces the loading line with the cards.
    assert '<li class="snippets-grid__status">Loading snippets…</li>' in html


@pytest.mark.parametrize("user", [None, "reader"])
def test_only_super_librarians_get_the_delete_control(client, user):
    headers = {"x-user": user} if user else {}
    assert 'data-can-delete="false"' in client.get("/snippets", headers=headers).text


def test_super_librarians_get_the_delete_control(client, super_librarian):
    assert 'data-can-delete="true"' in client.get("/snippets").text


@pytest.mark.parametrize("can_delete", [False, True])
def test_webpy_handler_renders_the_fastapi_body(monkeypatch, english_request, can_delete):
    """Until web.py's handler is retired, both servers render the same page body."""
    monkeypatch.delitem(context, "cssfile", raising=False)  # unset, as at the start of a request
    user = SimpleNamespace(is_super_librarian_or_higher=lambda: can_delete)
    monkeypatch.setattr(openlibrary_code, "get_current_user", lambda: user)

    result = openlibrary_code.snippets().GET()

    assert result.title == "Snippets"  # web.py's layout reads the title from here
    assert context.cssfile == "snippets"
    assert str(result) == render_jinja_template("snippets.html.jinja", can_delete=can_delete, covers_host=COVERS)


def test_snippets_page_does_not_read_webpy_ctx(client, webpy_leftovers):
    """The page renders without web.py's request state, which a FastAPI request must not touch."""
    response = client.get("/snippets", headers={"x-user": "reader"})

    assert response.status_code == 200
    assert webpy_leftovers not in response.text
