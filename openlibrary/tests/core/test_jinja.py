"""Tests for openlibrary.core.jinja — Jinja2 environment setup."""

import builtins
import io
import json
import pathlib
from collections.abc import Callable
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import jinja2
import jinja2.exceptions
import pytest
import web
from bs4 import BeautifulSoup
from lxml import html as lxml_html
from lxml.etree import ParseError as LxmlParseError
from markupsafe import Markup

from infogami.utils import macro
from openlibrary import i18n as i18n_module
from openlibrary.book_providers import Acquisition, ProviderReadButton
from openlibrary.core import jinja as jinja_module
from openlibrary.core import shell as shell_module
from openlibrary.core.fulltext import FulltextRow, Snippet
from openlibrary.core.helpers import commify, format_decimal
from openlibrary.core.jinja import get_jinja_env, register_jinja_helpers
from openlibrary.core.lending import get_read_button_state
from openlibrary.core.shell import PageMeta, ShellRequest
from openlibrary.core.shell.head import javascript_catalog_url
from openlibrary.i18n import load_translations
from openlibrary.plugins.upstream.code import static_url as upstream_static_url
from openlibrary.plugins.upstream.loan_status import LoanStatus
from openlibrary.plugins.worksearch.results import FulltextHit, TrendingBadge, build_search_result_row
from openlibrary.plugins.worksearch.series import SeriesEdge
from openlibrary.utils.request_context import req_context

MACROS_DIR = pathlib.Path(__file__).resolve().parents[3] / "openlibrary" / "macros"
TEMPLATES_DIR = pathlib.Path(__file__).resolve().parents[3] / "openlibrary" / "templates"


class RenderableUndefined(jinja2.Undefined):
    """An Undefined variant that never raises during rendering.

    Renders as ``""``, is always falsy, and chains attribute/item access to
    more ``RenderableUndefined`` instances.  This lets templates render
    without mock data — ``{% if var %}`` blocks are skipped, ``{% for item
    in list %}`` loops produce no iterations, ``{{ obj.attr }}`` produces
    ``""``.

    Intended for structural HTML validation where the goal is to verify
    the hardcoded template structure, not the data paths.
    """

    __eq__ = __ne__ = __lt__ = __gt__ = __le__ = __ge__ = lambda s, o: s
    __add__ = __radd__ = __sub__ = __rsub__ = __mul__ = __rmul__ = lambda s, o: RenderableUndefined()
    __truediv__ = __rtruediv__ = __floordiv__ = __rfloordiv__ = __mod__ = __rmod__ = lambda s, o: RenderableUndefined()
    __pow__ = __rpow__ = __pos__ = __neg__ = lambda s, *a: RenderableUndefined()

    def __int__(self) -> int:
        return 0

    def __float__(self) -> float:
        return 0.0

    def __complex__(self) -> complex:
        return 0j

    def __index__(self) -> int:
        return 0

    def __ceil__(self) -> int:
        return 0

    def __floor__(self) -> int:
        return 0

    def __round__(self, ndigits: int | None = None) -> RenderableUndefined:
        return RenderableUndefined()

    def __getattr__(self, name: str) -> RenderableUndefined:
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        return RenderableUndefined()

    def __getitem__(self, key: object) -> RenderableUndefined:
        return RenderableUndefined()

    def __call__(self, *args: Any, **kwargs: Any) -> RenderableUndefined:
        return RenderableUndefined()


def _create_validation_env() -> jinja2.Environment:
    """Create a Jinja environment with ``RenderableUndefined`` for structural validation.

    Mirrors the real environment's settings (autoescape, i18n, etc.) but
    uses ``RenderableUndefined`` instead of ``StrictUndefined`` so that
    templates render without mock data.
    """

    def _gettext(message: str) -> str:

        translations = load_translations(req_context.get().lang)
        return translations.ugettext(message) if translations else message

    def _ngettext(singular: str, plural: str, n: int) -> str:

        if translations := load_translations(req_context.get().lang):
            return translations.ungettext(singular, plural, n)
        return singular if n == 1 else plural

    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader([TEMPLATES_DIR, MACROS_DIR]),
        autoescape=True,
        undefined=RenderableUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        extensions=["jinja2.ext.i18n"],
    )
    env.install_gettext_callables(_gettext, _ngettext, newstyle=True)
    env.policies["ext.i18n.trimmed"] = True

    # Structural validation renders with ``RenderableUndefined`` data, so
    # ``tojson`` must coerce unknown values instead of raising. ``str(undefined)`` is ``""``.
    env.policies["json.dumps_function"] = lambda obj, **kwargs: json.dumps(obj, default=str, **kwargs)

    # Stubbed: this env only validates template structure, without infogami's
    # runtime template disk-loading or template globals.
    # The site shell's remaining Templetor subtemplates are stubbed out here.
    def _stub_render_templetor(name, *a, **kw):
        return ""

    env.globals["render_templetor_template"] = _stub_render_templetor

    env.globals["icon"] = lambda *a, **kw: ""

    # Templates that render a Vue component are passed vue_component_html; this
    # env has no component build output, so stub it the same way
    # render_templetor_template is stubbed above.
    def _stub_vue_component_html(*a, **kw):
        return ""

    env.globals["vue_component_html"] = _stub_vue_component_html

    # static_url is a true Jinja global (like icon) — used by many templates.
    # For validation, stub it so it does not require built files on disk.
    env.globals["static_url"] = lambda path: f"/static/{path}"
    register_jinja_helpers(env)

    return env


def assert_valid_html(html_string: str) -> None:
    """Assert that ``html_string`` is well-formed HTML with no orphan/mismatched tags.

    Uses lxml's HTML parser with ``recover=False``, which raises
    ``ParseError`` on unexpected closing tags (e.g., ``</span>`` without a
    matching ``<span>``).  Plain text (no HTML tags) is skipped.
    """
    if "<" not in html_string or ">" not in html_string:
        return  # plain text, nothing to validate

    # Duplicate IDs are not what this test checks, and libxml treats <a name> as an ID too.
    parser = lxml_html.HTMLParser(recover=False, collect_ids=False)
    try:
        # XML templates carry an encoding declaration, which lxml only accepts on bytes.
        lxml_html.fromstring(html_string.encode(), parser=parser)
    except LxmlParseError as e:
        # libxml2's HTML parser is HTML4-based and flags HTML5 semantic elements
        # (header, footer, nav, aside, main, section, details, summary) as invalid tags.
        msg = str(e)
        if "Tag " in msg and " invalid" in msg:
            return
        pytest.fail(f"Rendered HTML contains orphan/mismatched tags: {e}")


def test_site_layout_template_uses_jinja_template(monkeypatch, request_context_fixture):
    """The ``site`` pile entry should delegate to the Jinja site wrapper."""
    request_context_fixture(lang="en")
    rendered = "<html>"

    def mock_render(template_name, **kwargs):
        assert template_name == "shell/base.html.jinja"
        assert kwargs["page"] == "page"
        # Layout context is namespaced under `layout` to avoid collisions with page body
        assert "layout" in kwargs
        layout = kwargs["layout"]
        assert isinstance(layout, shell_module.LayoutContext)
        assert layout.show_ol_shell in (True, False)
        assert isinstance(layout.is_debug, bool)
        assert isinstance(layout.is_bot, bool)
        assert isinstance(layout.total_time_ms, float)
        assert isinstance(layout.supported_languages, list)
        assert isinstance(layout.git_rev_hash, str)
        assert isinstance(layout.lang, str)
        assert isinstance(layout.stats_summary, dict)
        assert isinstance(layout.stats_details, list)
        assert isinstance(layout.body_classes, list)
        assert isinstance(layout.body_attrs, list)
        assert isinstance(layout.body_class, str)
        assert isinstance(layout.active_ui_lang, dict)
        assert isinstance(layout.donate_script_url, str)
        assert layout.flash_messages == [] or isinstance(layout.flash_messages, list)
        assert layout.announcement_banner is None or hasattr(layout.announcement_banner, "content")
        assert layout.header.user is None or hasattr(layout.header.user, "key")
        assert isinstance(layout.ol_env, str)
        assert isinstance(layout.header.page_status_url, str)
        assert isinstance(layout.header.is_recognized_bot, bool)
        assert isinstance(layout.header.is_print_disabled, bool)
        assert isinstance(layout.header.homepath, str)
        assert isinstance(layout.header.my_books_props, dict)
        assert isinstance(layout.header.browse_links, list)
        assert isinstance(layout.header, shell_module.HeaderContext)
        assert isinstance(layout.head, shell_module.HeadContext)
        # No flat layout keys should leak into root context
        for key in (
            "show_ol_shell",
            "is_debug",
            "is_bot",
            "total_time_ms",
            "supported_languages",
            "git_rev_hash",
            "lang",
            "stats_summary",
            "stats_details",
            "body_classes",
            "body_attrs",
            "donate_script_url",
            "flash_messages",
            "announcement_banner",
            "user",
            "ol_env",
            "page_status_url",
            "is_recognized_bot",
            "is_print_disabled",
            "homepath",
            "my_books_props",
            "browse_links",
            "header",
            "head",
        ):
            assert key not in kwargs
        return rendered

    monkeypatch.setattr(jinja_module, "render_jinja_template", mock_render)
    for key, value in {"path": "/", "host": "localhost", "query": "", "env": {}}.items():
        monkeypatch.setattr(web.ctx, key, value, raising=False)

    site_template = shell_module.SiteLayoutTemplate()
    assert site_template.filename == "openlibrary/templates/shell/base.html.jinja"
    assert site_template("page") == rendered


class TestGetJinjaEnv:
    """Tests for get_jinja_env()."""

    def test_returns_configured_environment(self):
        """Should return a Jinja2 Environment with loaders for macros and templates."""
        env = get_jinja_env()
        assert isinstance(env, jinja2.Environment)
        assert isinstance(env.loader, jinja2.FileSystemLoader)

    def test_is_cached(self):
        """Should return the same object on repeated calls (functools.cache)."""
        env1 = get_jinja_env()
        env2 = get_jinja_env()
        assert env1 is env2

    def test_has_strict_undefined(self):
        """Should use StrictUndefined so undefined variables raise errors."""
        env = get_jinja_env()
        assert isinstance(env.undefined, type(jinja2.StrictUndefined))
        # Verify that accessing an undefined variable raises
        tpl = env.from_string("{{ nonexistent }}")

        with pytest.raises(jinja2.exceptions.UndefinedError):
            tpl.render()

    def test_has_gettext_globals(self):
        """Should have the _ (gettext) function in globals."""
        env = get_jinja_env()
        assert "_" in env.globals
        assert callable(env.globals["_"])

    def test_has_icon_global(self):
        """Should expose the icon macro as a global, so templates need no import."""
        env = get_jinja_env()
        assert "icon" in env.globals
        assert callable(env.globals["icon"])

    def test_has_render_templetor_template_global(self):
        """Should expose render_templetor_template in globals."""
        env = get_jinja_env()
        assert "render_templetor_template" in env.globals
        assert callable(env.globals["render_templetor_template"])

    def test_has_template_helpers_in_globals(self):
        """Should expose shared Jinja globals: static_url (true global, like icon)."""
        env = get_jinja_env()
        assert "static_url" in env.globals
        assert callable(env.globals["static_url"])
        # ctx is no longer exposed to Jinja — layout uses `layout` instead
        assert "ctx" not in env.globals

    def test_static_url_is_true_global(self, monkeypatch):
        """static_url is a true Jinja global (like icon), not a Template.globals fallback.

        It should remain available even when Template.globals is empty, and
        should still compute a hash when the file exists.
        """
        monkeypatch.setattr(web.template.Template, "globals", {})
        # Mock open so the test does not require built assets on disk.
        real_open = builtins.open

        def mock_open(path, *args, **kwargs):
            if "static/build/js/all.js" in str(path):
                return io.BytesIO(b"dummy")
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr("builtins.open", mock_open)

        upstream_static_url.cache_clear()
        get_jinja_env.cache_clear()
        env = get_jinja_env()
        assert "static_url" in env.globals
        assert callable(env.globals["static_url"])
        result = env.globals["static_url"]("build/js/all.js")
        assert result.startswith("/static/build/js/all.js")
        assert "?v=" in result
        upstream_static_url.cache_clear()
        get_jinja_env.cache_clear()

    def test_commify_and_format_decimal_use_request_context_lang(self, monkeypatch, request_context_fixture):
        """commify and format_decimal read req_context.lang rather than web.ctx.lang."""
        monkeypatch.setattr(web, "ctx", web.storage())
        request_context_fixture(lang="de")
        assert commify(1234) == "1.234"
        assert format_decimal(3.5) == "3,5"

    def test_commify_list_escapes_text_and_keeps_markup(self, request_context_fixture):
        request_context_fixture(lang="en")
        template = get_jinja_env().from_string("{{ items | commify_list }}")
        rendered = template.render(items=["<b>Ann</b>", Markup('<a href="/a">Bo</a>')])
        assert rendered == '&lt;b&gt;Ann&lt;/b&gt; and <a href="/a">Bo</a>'

    def test_has_autoescape_enabled(self):
        """Should have autoescaping enabled."""
        env = get_jinja_env()
        assert env.autoescape is True

    def test_has_trim_blocks_enabled(self):
        """Should have trim_blocks enabled."""
        env = get_jinja_env()
        assert env.trim_blocks is True

    def test_has_lstrip_blocks_enabled(self):
        """Should have lstrip_blocks enabled."""
        env = get_jinja_env()
        assert env.lstrip_blocks is True

    def test_can_load_and_render_affiliate_links_template(self, request_context_fixture, monkeypatch):
        """Should be able to load the AffiliateLinks.html.jinja template
        from the macros/ directory and render it with store data."""
        from openlibrary.plugins.openlibrary.partials import AffiliateStore  # noqa: PLC0415 partials imports code.py, which runs setup()

        request_context_fixture(lang="en")
        env = get_jinja_env()
        tpl = env.get_template("AffiliateLinks.html.jinja")
        output = tpl.render(
            stores=[AffiliateStore(key="teststore", analytics_key="TestStore", name="Test Store", link="https://example.com/book")],
            price_lookup=None,
        )
        # Should contain the store link
        assert "https://example.com/book" in output
        assert "Test Store" in output
        assert "affiliate-links-section" in output
        # No offers, so no price or detail line
        assert "buy-option__price" not in output
        assert "buy-option__details" not in output
        # Should not have HTML injection from store name
        assert "&gt;" not in output  # no encoded angle brackets from simple names

    def test_affiliate_links_template_renders_offer_details(self, request_context_fixture, monkeypatch):
        """Prices, per-condition counts, and the store's own notes all render."""
        from openlibrary.plugins.openlibrary.partials import AffiliateOffer, AffiliateStore  # noqa: PLC0415

        request_context_fixture(lang="en")
        env = get_jinja_env()
        monkeypatch.setitem(env.globals, "icon", lambda *a, **kw: "")
        store = AffiliateStore(
            key="betterworldbooks",
            analytics_key="BetterWorldBooks",
            name="Better World Books",
            link="https://example.com/book",
            offers=(
                AffiliateOffer(price="$9.99", amount=9.99, condition="new", quantity=3),
                AffiliateOffer(price="$4.28", amount=4.28, condition="used", quantity=12),
            ),
            availability="In Stock",
            seller="Example <Seller>",
        )
        output = env.get_template("AffiliateLinks.html.jinja").render(stores=[store], price_lookup=None)
        text = " ".join(lxml_html.fromstring(output).text_content().split())
        # Header shows the lowest price; details list cheapest first
        assert "Better World Books $4.28" in text
        assert text.index("12 used from $4.28") < text.index("3 new from $9.99")
        assert "In Stock" in text
        assert "Sold by Example <Seller>" in text
        assert "Example &lt;Seller&gt;" in output

    def test_translations_via_gettext_callables(self, monkeypatch, request_context_fixture):
        """Should translate ``{% trans %}`` blocks and ``{{ gettext() }}`` / ``{{ ngettext() }}``
        calls using the per-request translations installed by
        ``install_gettext_callables``.
        """

        class MockTranslations:
            """Stand-in for Babel ``Translations`` that returns canned data."""

            def ugettext(self, message: str) -> str:
                translations = {
                    "Hello": "Bonjour",
                    "Welcome": "Bienvenue",
                }
                return translations.get(message, message)

            def ungettext(self, singular: str, plural: str, n: int) -> str:
                translations = {
                    ("book", "books"): ("livre", "livres"),
                }
                if result := translations.get((singular, plural)):
                    return result[0] if n == 1 else result[1]
                return singular if n == 1 else plural

        original_load = i18n_module.load_translations

        def mock_load(lang: str):
            if lang == "fr":
                return MockTranslations()
            return original_load(lang)

        monkeypatch.setattr(i18n_module, "load_translations", mock_load)

        env = get_jinja_env()

        # --- {% trans %} block ---
        request_context_fixture(lang="fr")
        tpl = env.from_string("{% trans %}Hello{% endtrans %}")
        assert tpl.render() == "Bonjour"

        # --- {{ _() }} uses the same installed callable (auto-registered by Jinja) ---
        tpl = env.from_string("{{ _('Hello') }}")
        assert tpl.render() == "Bonjour"

        # --- {{ gettext() }} uses the installed callable (translates only) ---
        tpl = env.from_string("{{ gettext('Hello') }}")
        assert tpl.render() == "Bonjour"

        # --- {{ ngettext() }} with singular/plural ---
        tpl = env.from_string("{{ ngettext('book', 'books', 1) }}")
        assert tpl.render() == "livre"
        tpl = env.from_string("{{ ngettext('book', 'books', 2) }}")
        assert tpl.render() == "livres"

        # --- Fallback: English when no translation exists ---
        request_context_fixture(lang="en")
        tpl = env.from_string("{% trans %}Hello{% endtrans %}")
        assert tpl.render() == "Hello"

        # --- Fallback: language with no .mo file at all ---
        request_context_fixture(lang="de")
        tpl = env.from_string("{% trans %}Hello{% endtrans %}")
        assert tpl.render() == "Hello"


def test_ngettext_formats_named_placeholders(request_context_fixture):
    """Standard Jinja newstyle ngettext formats ``%(num)s`` placeholders."""
    request_context_fixture(lang="en")
    env = get_jinja_env()
    assert env.from_string("{{ ngettext('%(num)d book', '%(num)d books', 3) }}").render() == "3 books"
    assert env.from_string("{{ ngettext('%(num)d book', '%(num)d books', 1) }}").render() == "1 book"
    assert env.from_string("{{ ngettext('%(num)d book', '%(num)d books', 3, num=7) }}").render() == "7 books"


def _sample_search_row() -> dict[str, Any]:
    """A row with every optional part, built the way the page builds it."""
    work = {
        "key": "/works/OL1W",
        "title": "A Book",
        "author_key": ["OL21594A"],
        "author_name": ["Jane Austen"],
        "first_publish_year": 1813,
        "edition_count": 2,
        "ia": ["abook00", "abook01"],
        "editions": {"docs": [{"key": "/books/OL1M", "title": "A Book", "ia": ["abook00"]}]},
        "availability": {"is_lendable": True, "available_to_borrow": True},
    }
    highlighting = {"subject": ["<em>Fiction</em>"], "chapter": ["OL1M | 1|<em>Chapter</em>|12"]}
    return {"row": build_search_result_row(work, user=None, highlighting=highlighting, show_librarian_extras=True)}


def _sample_read_button() -> dict[str, Any]:
    button = get_read_button_state("abook00", borrow=True, listen=True, edition_key="OL1M", book_title="A Book")
    return {"button": button, "edition_key": "OL1M", "track_pattern": "CTAClick|{action}"}


def _sample_provider_read_button() -> dict[str, Any]:
    acquisition = Acquisition(access="borrow", format="web", price=None, url="https://lenny.example/borrow", provider_name="lenny")
    loan = {"read_url": "https://lenny.example/read", "return_url": "/borrow/lenny/OL1M/return", "expiry": "2026-12-05T00:00:00"}
    return {
        "button": ProviderReadButton(acquisition, "Lenny", loan),
        "edition_key": "OL1M",
        "track_pattern": "CTAClick|{action}",
        "show_locate": True,
        "redirect_to": "/books/OL1M",
    }


def _sample_loan_status() -> dict[str, Any]:
    doc = {"key": "/books/OL1M", "title": "A Book", "ocaid": "abook00", "loan": {"expiry": "2026-12-05T00:00:00"}}
    return {
        "status": LoanStatus.build(doc, user=None, lending_state="borrowed", is_book_page=True, debug=True),
        "size": "small",
        "track": "BookCarousel|{action}Click|trending",
        "redirect_to": "/books/OL1M",
    }


def _sample_fulltext_hit() -> dict[str, Any]:
    row = FulltextRow(ocaid="abook00", snippets=[Snippet([("the ", False), ("whale", True)])], edition={"key": "/books/OL1M", "title": "A Book"})
    return {"hit": FulltextHit(row, build_search_result_row(row.edition, user=None, cta=False)), "phrase": '"whale"'}


def _sample_book_page() -> SimpleNamespace:
    return SimpleNamespace(
        key="/books/OL1M",
        title="A Book",
        volumes=[],
        works=[],
        get_authors=list,
        get=lambda key, default=None: {"by_statement": ""}.get(key, default),
        get_cover_url=lambda size: None,
        get_cover_aspect_ratio=lambda: None,
        is_fake_record=lambda: True,
    )


def _sample_notes_modal_dialog() -> dict[str, Any]:
    work = web.storage(key="/works/OL1W", title="A Book")
    edition = web.storage(key="/books/OL1M", title="A Book", publishers=["Publisher"], edition_name="", publish_date="2000")
    return {"work": work, "edition": edition, "id": "notes-modal"}


def _sample_databar_work() -> dict[str, Any]:
    return {
        "page": _sample_book_page(),
        "affiliate_links": "",
        "editions_page": True,
        "loan_status_html": "<p>Borrow</p>",
    }


def _sample_table_of_contents() -> dict[str, Any]:
    chapter = SimpleNamespace(level=1, label="", title="Chapter 1", subtitle="", authors=[], pagenum=None, description=None)
    return {"table_of_contents": SimpleNamespace(entries=[chapter], min_level=1)}


# Macro files hold only definitions, so each macro is called with representative arguments.
SAMPLE_MACRO_CALLS: dict[tuple[str, str], dict[str, Any] | Callable[[], dict[str, Any]]] = {
    ("BookByline.html.jinja", "book_byline"): {
        "author_data": [{"name": "Jane Austen", "url": "/authors/OL21594A", "birth_date": "1775"}, {"name": "Anonymous"}],
        "limit": 1,
        "overflow_url": "/works/OL66554W",
        "show_years": True,
    },
    ("BookPreview.html.jinja", "book_preview"): {"ocaid": "abook00"},
    ("CarouselSkeleton.html.jinja", "carousel_skeleton"): {"title": "Trending", "title_link": True, "header": True, "see_all": True},
    ("CheckWorldcat.html.jinja", "check_worldcat"): {"edition_key": "OL1M"},
    ("CodeBlock.html.jinja", "code_block"): {"caller": lambda: "<p>An example</p>"},
    ("EditionNavBar.html.jinja", "edition_nav_bar"): {"reader_observations": {}, "edition_count": 1},
    ("FormatExpiry.html.jinja", "format_expiry"): {"expiry_utc": "2026-12-05T00:00:00Z", "expiry_display": "December 5, 2026"},
    ("FulltextHit.html.jinja", "fulltext_hit"): _sample_fulltext_hit,
    ("LoanStatus.html.jinja", "loan_status"): _sample_loan_status,
    ("NotesModal.html.jinja", "notes_modal"): {"link_markup": Markup("<span>Notes</span>")},
    ("NotesModalDialog.html.jinja", "notes_modal_dialog"): _sample_notes_modal_dialog,
    ("ObservationsModal.html.jinja", "observations_modal"): {
        "work": web.storage(key="/works/OL1W"),
        "link_markup": Markup('<a href="#">Reviews</a>'),
        "id": "stats",
    },
    ("Profile.html.jinja", "profile"): {"component_times": {"TotalTime": 1.0, "Page": 1.0}, "path": "/books/OL1M"},
    ("ShareModal.html.jinja", "share_modal"): {
        "share_links": [{"url": "https://example.org", "track": "Twitter", "icon": "link", "text": "Twitter"}],
        "page_url": "/books/OL1M",
        "link_markup": Markup("<button>Share</button>"),
        "domain": "openlibrary.org",
    },
    ("StarRatings.html.jinja", "star_ratings"): {
        "work": web.storage(key="/works/OL1W", title="A Book"),
        "edition": web.storage(key="/books/OL1M", title="A Book"),
        "h": SimpleNamespace(get_preserve_intent_attrs=lambda *args, **kwargs: ""),
    },
    ("StarRatingsStats.html.jinja", "star_ratings_stats"): {
        "work": SimpleNamespace(
            get_rating_stats=lambda: {"avg_rating": 4.0, "num_ratings": 1},
            get_num_users_by_bookshelf=lambda: {"want-to-read": 2},
        )
    },
    ("SubjectTags.html.jinja", "subject_tags"): {
        "work": SimpleNamespace(
            key="/works/OL1W",
            get_subjects=lambda: ["Fiction"],
            subject_people=[],
            subject_places=[],
            subject_times=[],
        ),
        "tags": ["Subjects"],
        "h": SimpleNamespace(subject_name_to_key=lambda subject, prefix="": f"/subjects/{prefix}{subject}"),
    },
    ("TableOfContents.html.jinja", "table_of_contents"): _sample_table_of_contents,
    ("databarView.html.jinja", "databar_view"): {
        "databar": SimpleNamespace(
            author_link=None,
            date="today",
            history_url="/books/OL1M?m=history",
            edit_url="/books/OL1M/edit",
            show_edit=True,
        )
    },
    ("databarWork.html.jinja", "databar_work"): _sample_databar_work,
    ("icon.html.jinja", "icon"): {"name": "search", "label": "Search", "extra_class": "x", "slot": "icon-start"},
    ("NotInLibrary.html.jinja", "not_in_library"): {},
    ("PreviewSearchInside.html.jinja", "preview_search_inside"): {"ocaid": "abook00"},
    ("ReadButton.html.jinja", "read_button"): _sample_read_button,
    ("ReadingOptionsMenu.html.jinja", "reading_options_menu"): {"edition_key": "OL1M", "listen_url": "/listen", "listen_track_name": "CTAClick|Listen"},
    ("ReturnForm.html.jinja", "return_form"): {
        "action_url": "/borrow/ia/abook00",
        "expiry": datetime(2026, 12, 5),
        "redirect_to": "/books/OL1M",
        "track_name": "LoanStatus|ReturnClick",
    },
    ("SearchResultsWork.html.jinja", "search_result"): _sample_search_row,
    ("SeriesChip.html.jinja", "series_chip"): {"series": SeriesEdge("OL326110L", "Harry Potter", "3", 7)},
    ("StarRatingsByline.html.jinja", "star_ratings_byline"): {"ratings_count": 3, "ratings_average": 3.5, "want_to_read_count": 1200},
    ("StarRatingsComponent.html.jinja", "star_ratings"): {"ratings_count": 3, "ratings_average": 3.5},
    ("TrendingBadge.html.jinja", "trending_badge"): {"badge": TrendingBadge(1.5, [2, 0, 0, 0, 0, 0, 0, 4])},
    ("TruncateString.html.jinja", "truncate_string"): {"s": "A long title", "n": 5},
    ("book_providers/read_button.html.jinja", "provider_read_button"): _sample_provider_read_button,
}


def test_icon_macro():
    env = get_jinja_env()
    html = env.from_string('a{{ icon("search") }}b').render()
    # Icons sit inline in text, so whitespace around the svg would show
    assert html.startswith("a<svg ")
    assert html.endswith("</svg>b")
    svg = BeautifulSoup(html, "lxml").svg
    assert svg.attrs == {"class": ["ol-icon", "ol-icon--md"], "focusable": "false", "aria-hidden": "true"}
    assert svg.use["href"] == f"{env.globals['icon_sprite_url']()}#icon-search"


def test_icon_macro_with_every_option():
    html = str(get_jinja_env().globals["icon"]("x", size="sm", label='"Close" <it>', extra_class="extra", slot="icon-end"))
    assert BeautifulSoup(html, "lxml").svg.attrs == {
        "class": ["ol-icon", "ol-icon--sm", "extra"],
        "focusable": "false",
        "slot": "icon-end",
        "role": "img",
        "aria-label": '"Close" <it>',
    }


def test_templetor_icon_macro_matches_the_jinja_one():
    macro.load_macros("openlibrary", lazy=True)
    kwargs = {"size": "sm", "label": '"Close"', "extra_class": "extra", "slot": "icon-end"}
    assert str(macro.macrostore["icon"]("x", **kwargs)).strip() == str(get_jinja_env().globals["icon"]("x", **kwargs))


def test_every_sampled_macro_renders_valid_html(request_context_fixture, subtests):
    request_context_fixture(lang="en")
    macro.load_macros("openlibrary", lazy=True)
    env = get_jinja_env()
    for (template, name), args in SAMPLE_MACRO_CALLS.items():
        with subtests.test(macro=f"{template}:{name}"):
            output = getattr(env.get_template(template).module, name)(**(args() if callable(args) else args))
            assert output.strip()
            assert_valid_html(str(output))


# Where shared component macros live. The design and contribute pages' own macro files are not shared, so not scanned.
COMPONENT_DIRS = (MACROS_DIR, TEMPLATES_DIR / "book_providers")


def _public_macros_of_macro_only_files() -> list[tuple[str, str]]:
    """Every exported macro in a component file that holds only definitions and imports."""
    env = get_jinja_env()
    found = []
    for directory in COMPONENT_DIRS:
        for path in sorted(directory.glob("*.jinja")):
            body = [
                node
                for node in env.parse(path.read_text()).body
                if not (isinstance(node, jinja2.nodes.Output) and all(isinstance(n, jinja2.nodes.TemplateData) and not n.data.strip() for n in node.nodes))
            ]
            if any(isinstance(node, jinja2.nodes.Macro) for node in body) and all(
                isinstance(node, jinja2.nodes.Macro | jinja2.nodes.FromImport | jinja2.nodes.Import) for node in body
            ):
                name = path.relative_to(MACROS_DIR if directory == MACROS_DIR else TEMPLATES_DIR).as_posix()
                found += [(name, node.name) for node in body if isinstance(node, jinja2.nodes.Macro) and not node.name.startswith("_")]
    return found


def test_every_macro_in_a_macro_file_has_a_sample_call():
    """A macro-only file renders nothing on its own, so only a sample call checks its HTML."""
    missing = [macro for macro in _public_macros_of_macro_only_files() if macro not in SAMPLE_MACRO_CALLS]
    assert not missing, f"Add these to SAMPLE_MACRO_CALLS: {missing}"


def test_all_jinja_templates_render_valid_html(request_context_fixture, subtests):
    """Every ``.jinja`` template should render structurally valid HTML.

    Uses ``RenderableUndefined`` so templates render without mock data.
    Structural validation uses lxml's ``recover=False`` parser to catch
    orphan closing tags like ``</span>`` without a matching ``<span>``.
    """
    request_context_fixture(lang="en")
    env = _create_validation_env()

    macros = list(MACROS_DIR.glob("*.jinja"))
    templates = list(TEMPLATES_DIR.rglob("*.jinja"))

    assert macros or templates, f"No .jinja files found in {MACROS_DIR} or {TEMPLATES_DIR}"

    for path in sorted(macros):
        with subtests.test(template=path.name):
            tpl = env.get_template(path.name)
            output = tpl.render()
            assert_valid_html(output)

    for path in sorted(templates):
        rel = path.relative_to(TEMPLATES_DIR)
        with subtests.test(template=rel.as_posix()):
            tpl = env.get_template(rel.as_posix())
            output = tpl.render()
            assert_valid_html(output)


def _layout(title: str = "", **page_values) -> shell_module.LayoutContext:
    req = ShellRequest(path="/", readable_path="/", query_string="", host="localhost")
    return shell_module.LayoutContext.build(req=req, page=PageMeta(title=title, **page_values), user=None)


def _render_head(monkeypatch, _title: str = "", **page_values):
    """Render shell/head.html.jinja from a real LayoutContext for the given page."""
    env = get_jinja_env()
    monkeypatch.setitem(env.globals, "static_url", lambda p: f"/static/{p}")
    return env.get_template("shell/head.html.jinja").render(layout=_layout(_title, **page_values))


def test_head_renders_shell(monkeypatch, request_context_fixture):
    """The Jinja head should render canonical URL, title, description and scripts."""
    request_context_fixture(lang="en")
    html = _render_head(monkeypatch, _title="My Page")
    assert 'rel="canonical"' in html
    assert "<title>My Page | Open Library</title>" in html
    assert "Open Library is an open, editable library catalog" in html
    assert '<script type="application/json" id="ol-experiments">{}</script>' in html
    assert '<script src="/static/build/js/matomoSetup.js"' in html
    assert '<script src="/static/build/js/clientJs.js"></script>' in html
    assert 'data-days-registered="visitor"' in html
    assert "/static/build/css/page-user.css" in html


@pytest.mark.parametrize(
    ("lang", "expected"),
    [
        ("es", '<script src="/static/build/i18n/es.js?v=hash"></script>'),
        ("en", None),
        # Not a language code, so it never becomes a path.
        ("../../x", None),
    ],
)
def test_head_loads_the_javascript_catalog(monkeypatch, request_context_fixture, lang, expected):
    request_context_fixture(lang=lang)
    monkeypatch.setattr("openlibrary.plugins.upstream.code.static_url", lambda path: f"/static/{path}?v=hash")
    html = _render_head(monkeypatch)
    if expected:
        assert expected in html
    else:
        assert "build/i18n/" not in html


def test_javascript_catalog_url_is_none_before_make_i18n(monkeypatch):
    """No file yet (a checkout that hasn't run ``make i18n``): the page loads no catalog and shows English."""

    def missing(path):
        raise FileNotFoundError(path)

    monkeypatch.setattr("openlibrary.plugins.upstream.code.static_url", missing)
    assert javascript_catalog_url("es") is None
    assert javascript_catalog_url("es", "explore") is None


def test_javascript_catalog_url_only_serves_known_pages(monkeypatch):
    monkeypatch.setattr("openlibrary.plugins.upstream.code.static_url", lambda path: f"/static/{path}")
    assert javascript_catalog_url("es", "explore") == "/static/build/i18n/es.explore.js"
    assert javascript_catalog_url("es", "../../x") is None


def test_head_omits_analytics_for_bots(monkeypatch, request_context_fixture):
    """Bots must not get the Matomo setup."""
    request_context_fixture(lang="en", is_bot=True)
    html = _render_head(monkeypatch)
    assert "matomoSetup.js" not in html
    # Bots still get the pre-paint layout that CSS keys on client-js.
    assert "clientJs.js" in html


def test_head_omits_analytics_when_the_page_disables_it(monkeypatch, request_context_fixture):
    request_context_fixture(lang="en")
    assert "matomoSetup.js" not in _render_head(monkeypatch, disable_analytics=True)


def test_head_escapes_page_values_unless_markup(monkeypatch, request_context_fixture):
    """Title, links and metatags are escaped like description, unless they're Markup (web.py's, already escaped)."""
    request_context_fixture(lang="en")
    html = _render_head(
        monkeypatch,
        _title="<em>Raw</em>",
        description="a <b> & c",
        robots="noindex,nofollow",
        links=('<link rel="alternate" href="/x">',),
        metatags=('<meta name="custom" content="v">',),
    )
    assert "a &lt;b&gt; &amp; c" in html
    assert '<meta name="robots" content="noindex,nofollow" />' in html
    assert "&lt;em&gt;Raw&lt;/em&gt; | Open Library" in html
    assert "&lt;link rel=&#34;alternate&#34; href=&#34;/x&#34;&gt;" in html
    assert '<meta name="custom"' not in html

    html = _render_head(
        monkeypatch,
        _title=Markup("Tom &amp; Jerry"),
        links=(Markup('<link rel="alternate" href="/x">'),),
        metatags=(Markup('<meta name="custom" content="v">'),),
    )
    assert "<title>Tom &amp; Jerry | Open Library</title>" in html
    assert '<link rel="alternate" href="/x">' in html
    assert '<meta name="custom" content="v">' in html


def test_head_embeds_sentry_config_when_enabled(monkeypatch, request_context_fixture):
    """An enabled Sentry client should emit trace/baggage metas and the frontend config."""
    request_context_fixture(lang="en")
    sentry = type(
        "Sentry",
        (),
        {
            "enabled": True,
            "get_traceparent": lambda self: "TRACE",
            "get_baggage": lambda self: "BAGGAGE",
            "get_frontend_config": lambda self: {"dsn": "https://x"},
        },
    )()
    monkeypatch.setattr("openlibrary.utils.sentry.get_sentry", lambda: sentry)
    html = _render_head(monkeypatch)
    assert '<meta name="sentry-trace" content="TRACE">' in html
    assert '<meta name="baggage" content="BAGGAGE">' in html
    assert '<script type="application/json" id="ol-sentry-config">{"dsn": "https://x"}</script>' in html


def test_site_shell_renders_with_real_layout_context(monkeypatch, request_context_fixture):
    """shell/base.html.jinja must render end-to-end with a real LayoutContext.

    Uses StrictUndefined (the real env), so a missing head field or an
    unwired include fails loudly here rather than in production.
    """
    request_context_fixture(lang="en")
    env = get_jinja_env()
    monkeypatch.setitem(env.globals, "static_url", lambda p: f"/static/{p}")
    monkeypatch.setitem(env.globals, "icon", lambda *a, **kw: "")
    layout = _layout("Shell Test")
    html = env.get_template("shell/base.html.jinja").render(page="<p>hi</p>", layout=layout)
    assert "<head>" in html
    assert "<title>Shell Test | Open Library</title>" in html
    assert '<meta name="ol-icon-sprite"' in html
    assert "<p>hi</p>" in html


def test_third_party_scripts_load_async(monkeypatch, request_context_fixture):
    """donate.js and athena.js come from archive.org; a slow fetch must not block rendering."""
    request_context_fixture(lang="en")
    env = get_jinja_env()
    monkeypatch.setitem(env.globals, "static_url", lambda p: f"/static/{p}")
    monkeypatch.setitem(env.globals, "icon", lambda *a, **kw: "")
    layout = _layout()
    soup = BeautifulSoup(env.get_template("shell/base.html.jinja").render(page="", layout=layout), "lxml")

    donate = soup.find("script", src=layout.donate_script_url)
    assert donate is not None
    assert donate.has_attr("async")
    assert donate["data-platform"] == "ol"

    athena = soup.find("script", src="/cdn/archive.org/athena.js")
    assert athena is not None
    assert athena.has_attr("async")
