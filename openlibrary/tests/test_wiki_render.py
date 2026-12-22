"""`render_wiki_body`: the FastAPI port of Infogami's `format()` for page bodies.

A page body is editable by anyone with wiki access, so most of these pin the
security rules in #14388 rather than the happy path: body text is never
compiled as a template, and only the registry's macros can run.
"""

from unittest.mock import MagicMock, patch

import pytest
import web

from infogami.utils import view
from openlibrary.core import wiki_render
from openlibrary.core.wiki_render import build_macro_registry, render_wiki_body
from openlibrary.plugins.upstream.utils import get_markdown

REGISTRY_NAMES = {"QueryCarousel", "ListCarousel", "PageList", "SubjectSearch", "iframe"}


def test_registry_holds_exactly_the_macros_a_page_body_may_call():
    assert set(build_macro_registry()) == REGISTRY_NAMES


@pytest.mark.parametrize(
    ("body", "literal"),
    [
        ("{{ config }}", "{{ config }}"),
        ("{% for x in y %}{% endfor %}", "{% for x in y %}{% endfor %}"),
        ("$var", "$var"),
        ("$:unsafe_thing", "$:unsafe_thing"),
        ("{{ request.application }}", "{{ request.application }}"),
    ],
)
def test_template_syntax_in_a_body_is_text_not_code(body, literal):
    """Nothing compiles the body, so template syntax survives as characters."""
    assert literal in render_wiki_body(body)


def test_a_body_is_markdown_so_dunder_names_emphasise_rather_than_evaluate():
    """`__class__` is bold in Markdown. It is still never looked up on an object."""
    assert render_wiki_body("{{ self.__class__ }}").strip() == "<p>{{ self.<strong>class</strong> }}\n</p>"


def test_an_unknown_macro_renders_the_same_text_web_py_shows():
    assert "Unknown macro: <pre>NoSuchMacro</pre>" in render_wiki_body("{{NoSuchMacro()}}")


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        ("{{QueryCarousel(evil())}}", "ERROR: Invalid arg: {{QueryCarousel(evil())}}"),
        ("{{QueryCarousel(1+1)}}", "ERROR: Invalid arg: {{QueryCarousel(1+1)}}"),
        ("{{QueryCarousel(QUERY)}}", "ERROR: Invalid arg: {{QueryCarousel(QUERY)}}"),
        # Quotes come back escaped: the echoed call is page text. See
        # test_a_bad_macro_call_is_escaped_before_it_reaches_the_page.
        ('{{QueryCarousel(nope="x", this=3*3)}}', "ERROR: Invalid keyword arg: {{QueryCarousel(nope=&quot;x&quot;, this=3*3)}}"),
    ],
)
def test_only_literal_macro_arguments_are_accepted(call, expected):
    """`macro_eval` walks the AST, so an argument that isn't a constant never runs."""
    with patch.object(wiki_render, "build_macro_registry", return_value={"QueryCarousel": MagicMock(side_effect=AssertionError("must not be called"))}):
        assert expected in render_wiki_body(call)


def test_a_macro_that_raises_does_not_blank_the_page():
    registry = {"SubjectSearch": MagicMock(side_effect=ValueError("boom"))}
    with patch.object(wiki_render, "build_macro_registry", return_value=registry):
        html = render_wiki_body("before\n\n{{SubjectSearch()}}\n\nafter")
    assert "SubjectSearch failed with error" in html
    assert "before" in html
    assert "after" in html


def test_a_macro_error_message_is_escaped():
    registry = {"SubjectSearch": MagicMock(side_effect=ValueError("<script>x</script>"))}
    with patch.object(wiki_render, "build_macro_registry", return_value=registry):
        html = render_wiki_body("{{SubjectSearch()}}")
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_a_registered_macro_is_called_with_its_literal_arguments():
    iframe = MagicMock(return_value="<iframe></iframe>")
    with patch.object(wiki_render, "build_macro_registry", return_value={"iframe": iframe}):
        html = render_wiki_body('{{iframe("https://archive.org/details/foo", width="100")}}')
    iframe.assert_called_once_with("https://archive.org/details/foo", width="100")
    assert "<iframe></iframe>" in html


def test_macro_output_is_not_markdown_escaped():
    """Macros are substituted after conversion, as in Infogami's `format`."""
    with patch.object(wiki_render, "build_macro_registry", return_value={"SubjectSearch": lambda: '<form action="/search/subjects"></form>'}):
        assert '<form action="/search/subjects"></form>' in render_wiki_body("{{SubjectSearch()}}")


def test_markdown_still_renders_around_a_macro():
    with patch.object(wiki_render, "build_macro_registry", return_value={"SubjectSearch": lambda: "<form></form>"}):
        html = render_wiki_body("# Title\n\n{{SubjectSearch()}}\n\nSome *text*.")
    assert "<h1>Title</h1>" in html
    assert "<em>text</em>" in html
    assert "<form></form>" in html


def test_rendering_reads_no_web_ctx(monkeypatch):
    """FastAPI never populates `web.ctx`; touching it would AttributeError."""
    monkeypatch.setattr(web, "ctx", web.storage())
    html = render_wiki_body("# Hi\n\nA [link](https://openlibrary.org) and **bold**.")
    assert "<h1>Hi</h1>" in html


def test_an_empty_body_renders_empty():
    assert render_wiki_body("").strip() == ""
    assert render_wiki_body(None).strip() == ""


def test_page_list_reads_the_request_scoped_site(monkeypatch):
    """Infogami's `list_pages` goes through the thread-local site, which FastAPI lacks."""
    current = MagicMock()
    current.things.return_value = ["/help/a"]
    current.get.return_value = web.storage(key="/help/a", type=web.storage(key="/type/page"))
    monkeypatch.setattr(wiki_render, "site", MagicMock(get=MagicMock(return_value=current)))

    html = render_wiki_body("{{PageList()}}", path="/help", homepath="")

    assert "/help/a" in html
    assert current.things.call_args[0][0]["key~"] == "/help/*"


def test_page_list_prefers_the_requests_path_over_the_macro_argument(monkeypatch):
    current = MagicMock()
    current.things.return_value = []
    monkeypatch.setattr(wiki_render, "site", MagicMock(get=MagicMock(return_value=current)))

    render_wiki_body('{{PageList(path="/from-body")}}', path="/from-request")

    assert current.things.call_args[0][0]["key~"] == "/from-request/*"


def _webpy_format(text: str) -> str:
    """What web.py renders for a page body today.

    `openlibrary.plugins.upstream.utils.setup` patches Infogami's `get_markdown`
    to Open Library's at startup, so production `format()` is Infogami's with an
    OLMarkdown inside. Patching here reproduces that without running setup.
    """
    with patch.object(view, "get_markdown", get_markdown):
        return view.format(text)


@pytest.mark.parametrize(
    ("label", "body"),
    [
        ("about-style prose", "# About us\n\nOpen Library is an *open* project.\nSecond line, same paragraph.\n\n- one\n- two\n"),
        ("help-style links", "See the [FAQ](/help/faq) or https://openlibrary.org for more.\n"),
        ("collections-style raw html", '<div class="collection-intro">\n  <p>Curated <b>books</b>.</p>\n</div>\n\nAnd a paragraph.\n'),
        ("suppress-title marker", "<!--suppress-title-->\n\nBody text.\n"),
        ("code and quotes", '> quoted\n\n    indented code\n\n`inline` and "quotes".\n'),
        ("unknown macro", "{{NoSuchMacro()}}"),
        ("template syntax", "{{ config }} and {% for x in y %}{% endfor %} and $var\n"),
        ("empty", ""),
    ],
)
def test_matches_webpy_format(label, body):
    """The port reproduces web.py's output for these bodies, byte for byte.

    Bodies that call a *registered* macro can't be compared this way: Infogami's
    `macrostore` is empty under test, so `format()` reports even `QueryCarousel`
    as unknown, where production and the registry both run it. Those cases are
    covered by the macro tests above.
    """
    assert render_wiki_body(body) == _webpy_format(body)


@pytest.mark.parametrize("payload", ["<script>MARKER</script>", "<img src=y onerror=MARKER>", "</pre><b>MARKER</b>"])
def test_a_bad_macro_call_is_escaped_before_it_reaches_the_page(payload):
    """`macro_eval` echoes the call back, and macros land after sanitization.

    web.py echoes it raw. The body is editor-controlled, so the port escapes it.
    """
    with patch.object(wiki_render, "build_macro_registry", return_value={"QueryCarousel": lambda *a, **k: "<ok/>"}):
        html = render_wiki_body(f"{{{{QueryCarousel({payload})}}}}")
    assert "MARKER" in html, "the error should still name the offending call"
    assert "<script>" not in html
    assert "<img" not in html
    assert "&lt;" in html


def _capture_query_carousel(monkeypatch) -> list[dict]:
    """Record the kwargs `QueryCarousel` forwards to `partials.query_carousel`."""
    calls: list[dict] = []

    def fake(**kwargs):
        calls.append(kwargs)
        return "<carousel/>"

    monkeypatch.setattr("openlibrary.plugins.openlibrary.partials.query_carousel", fake)
    return calls


def test_query_carousel_forwards_every_argument(monkeypatch):
    """Pins the 12-argument hand-off; a swapped keyword would only fail at render time."""
    calls = _capture_query_carousel(monkeypatch)
    html = render_wiki_body(
        '{{QueryCarousel("subject:fiction", title="Fiction", sort="old", key="k", limit=5,'
        ' search=True, has_fulltext_only=False, url="/u", layout="wide",'
        " user_lang_only=True, fallback=True, safe_mode=False)}}",
        lang="fr",
    )
    assert "<carousel/>" in html
    assert calls == [
        {
            "query": "subject:fiction",
            "title": "Fiction",
            "sort": "old",
            "key": "k",
            "limit": 5,
            "search": True,
            "has_fulltext_only": False,
            "url": "/u",
            "layout": "wide",
            "user_lang_only": True,
            "fallback": True,
            "safe_mode": False,
            "lang": "fr",
        }
    ]


def test_query_carousel_defaults_match_the_macro_template(monkeypatch):
    calls = _capture_query_carousel(monkeypatch)
    render_wiki_body('{{QueryCarousel("subject:fiction")}}', lang="fr")
    assert calls[0] == {
        "query": "subject:fiction",
        "title": None,
        "sort": "new",
        "key": "",
        "limit": 20,
        "search": False,
        "has_fulltext_only": True,
        "url": None,
        "layout": "ol-carousel",
        "user_lang_only": False,
        "fallback": False,
        "safe_mode": True,
        "lang": None,
    }


def test_the_reader_lang_is_only_sent_when_the_macro_asks_for_it(monkeypatch):
    calls = _capture_query_carousel(monkeypatch)
    render_wiki_body('{{QueryCarousel("q", user_lang_only=False)}}', lang="fr")
    render_wiki_body('{{QueryCarousel("q", user_lang_only=True)}}', lang="fr")
    assert [c["lang"] for c in calls] == [None, "fr"]


def test_list_carousel_sends_its_list_key_as_the_query(monkeypatch):
    calls = _capture_query_carousel(monkeypatch)
    html = render_wiki_body('{{ListCarousel("/people/mek/lists/OL104L", title="Mek", limit=3, layout="wide")}}')
    assert "<carousel/>" in html
    assert calls[0]["query"] == "/people/mek/lists/OL104L"
    assert calls[0]["title"] == "Mek"
    assert calls[0]["limit"] == 3
    assert calls[0]["layout"] == "wide"
    # A list carousel never searches, and never narrows to the reader's language.
    assert calls[0]["search"] is False
    assert calls[0]["user_lang_only"] is False
    assert calls[0]["lang"] is None
