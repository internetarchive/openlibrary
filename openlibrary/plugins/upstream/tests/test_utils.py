import json
from collections.abc import Sequence
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest
import web

from infogami import config
from infogami.utils import macro, view
from openlibrary.catalog.add_book.tests.conftest import add_languages  # noqa: F401

from .. import utils

if TYPE_CHECKING:
    from openlibrary.mocks.mock_infobase import MockSite


def test_url_quote():
    assert utils.url_quote("https://foo bar") == "https%3A%2F%2Ffoo+bar"
    assert utils.url_quote("abc") == "abc"
    assert utils.url_quote("Kabitā") == "Kabit%C4%81"
    assert utils.url_quote("Kabit\u0101") == "Kabit%C4%81"


def test_urlencode():
    f = utils.urlencode
    assert f({}) == "", "empty dict"
    assert f([]) == "", "empty list"
    assert f({"q": "hello"}) == "q=hello", "basic dict"
    assert f({"q": ""}) == "q=", "empty param value"
    assert f({"q": None}) == "q=None", "None param value"
    assert f([("q", "hello")]) == "q=hello", "basic list"
    assert f([("x", "3"), ("x", "5")]) == "x=3&x=5", "list with multi keys"
    assert f({"q": "a b c"}) == "q=a+b+c", "handles spaces"
    assert f({"q": "a$$"}) == "q=a%24%24", "handles special ascii chars"
    assert f({"q": "héé"}) == "q=h%C3%A9%C3%A9"
    assert f({"q": "héé"}) == "q=h%C3%A9%C3%A9", "handles unicode without the u?"
    assert f({"q": 1}) == "q=1", "numbers"
    assert f({"q": ["test"]}) == "q=%5B%27test%27%5D", "list"
    assert f({"q": "αβγ"}) == "q=%CE%B1%CE%B2%CE%B3", "unicode without the u"
    assert f({"q": "αβγ".encode()}) == "q=%CE%B1%CE%B2%CE%B3", "uf8 encoded unicode"
    assert f({"q": "αβγ"}) == "q=%CE%B1%CE%B2%CE%B3", "unicode"


def test_entity_decode():
    assert utils.entity_decode("&gt;foo") == ">foo"
    assert utils.entity_decode("<h1>") == "<h1>"


@pytest.mark.parametrize(
    ("isni", "expected"),
    [
        ("0000000121309873", "0000 0001 2130 9873"),
        ("0000 0001 2130 9873", "0000 0001 2130 9873"),
        ("000000000000000x", "0000 0000 0000 000X"),
        ("not-an-isni", "not-an-isni"),
    ],
)
def test_format_isni_display_value(isni, expected):
    assert utils.format_isni_display_value(isni) == expected


def test_format_author_identifier_value_only_formats_isni():
    assert utils.format_author_identifier_value("isni", "0000000121309873") == "0000 0001 2130 9873"
    assert utils.format_author_identifier_value("viaf", "123456") == "123456"


def test_set_share_links():
    class TestContext:
        def __init__(self):
            self.share_links = None

    test_context = TestContext()
    utils.set_share_links(url="https://foo.com", title="bar", view_context=test_context)
    assert test_context.share_links == [
        {
            "text": "Facebook",
            "url": "https://www.facebook.com/sharer/sharer.php?u=https%3A%2F%2Ffoo.com",
            "icon": "brand-facebook",
            "track": "Facebook",
        },
        {
            "text": "X (Twitter)",
            "url": "https://x.com/intent/post?url=https%3A%2F%2Ffoo.com&via=openlibrary&text=Check+this+out%3A+bar",
            "icon": "brand-x",
            "track": "Twitter",
        },
        {
            "text": "Pinterest",
            "url": "https://pinterest.com/pin/create/link/?url=https%3A%2F%2Ffoo.com&description=Check+this+out%3A+bar",
            "icon": "brand-pinterest",
            "track": "Pinterest",
        },
    ]


def test_set_share_links_unicode():
    # example work that has a unicode title: https://openlibrary.org/works/OL14930766W/Kabit%C4%81
    class TestContext:
        def __init__(self):
            self.share_links = None

    test_context = TestContext()
    utils.set_share_links(url="https://foo.\xe9", title="b\u0101", view_context=test_context)
    assert test_context.share_links == [
        {
            "text": "Facebook",
            "url": "https://www.facebook.com/sharer/sharer.php?u=https%3A%2F%2Ffoo.%C3%A9",
            "icon": "brand-facebook",
            "track": "Facebook",
        },
        {
            "text": "X (Twitter)",
            "url": "https://x.com/intent/post?url=https%3A%2F%2Ffoo.%C3%A9&via=openlibrary&text=Check+this+out%3A+b%C4%81",
            "icon": "brand-x",
            "track": "Twitter",
        },
        {
            "text": "Pinterest",
            "url": "https://pinterest.com/pin/create/link/?url=https%3A%2F%2Ffoo.%C3%A9&description=Check+this+out%3A+b%C4%81",
            "icon": "brand-pinterest",
            "track": "Pinterest",
        },
    ]


def test_item_image():
    assert utils.item_image("//foo") == "https://foo"
    assert utils.item_image(None, "bar") == "bar"
    assert utils.item_image(None) is None


def test_canonical_url():
    web.ctx.path = "/authors/Ayn_Rand"
    web.ctx.query = ""
    web.ctx.host = "www.openlibrary.org"
    request = utils.Request()

    url = "https://www.openlibrary.org/authors/Ayn_Rand"
    assert request.canonical_url == url

    web.ctx.query = "?sort=newest"
    url = "https://www.openlibrary.org/authors/Ayn_Rand"
    assert request.canonical_url == url

    web.ctx.query = "?page=2"
    url = "https://www.openlibrary.org/authors/Ayn_Rand?page=2"
    assert request.canonical_url == url

    web.ctx.query = "?page=2&sort=newest"
    url = "https://www.openlibrary.org/authors/Ayn_Rand?page=2"
    assert request.canonical_url == url

    web.ctx.query = "?sort=newest&page=2"
    url = "https://www.openlibrary.org/authors/Ayn_Rand?page=2"
    assert request.canonical_url == url

    web.ctx.query = "?sort=newest&page=2&mode=e"
    url = "https://www.openlibrary.org/authors/Ayn_Rand?page=2"
    assert request.canonical_url == url

    web.ctx.query = "?sort=newest&page=2&mode=e&test=query"
    url = "https://www.openlibrary.org/authors/Ayn_Rand?page=2&test=query"
    assert request.canonical_url == url

    web.ctx.query = "?sort=new&mode=2"
    url = "https://www.openlibrary.org/authors/Ayn_Rand"
    assert request.canonical_url == url

    # Revision selectors for history and diff links.
    web.ctx.query = "?b=8&a=3"
    url = "https://www.openlibrary.org/authors/Ayn_Rand"
    assert request.canonical_url == url

    # Presentation and the librarian toggle go; pagination stays.
    web.ctx.query = "?page=2&layout=grid&show_page_status=1"
    url = "https://www.openlibrary.org/authors/Ayn_Rand?page=2"
    assert request.canonical_url == url

    # A query changes what the page shows, so it stays.
    web.ctx.query = "?q=anthem&page=2&ref=ol"
    url = "https://www.openlibrary.org/authors/Ayn_Rand?q=anthem&page=2"
    assert request.canonical_url == url

    # A work canonicalizes without the edition it happens to be showing.
    web.ctx.path = "/works/OL1W/Title"
    web.ctx.query = "?edition=key:/books/OL1M&_autoReadAloud=show&ref=ol"
    url = "https://www.openlibrary.org/works/OL1W/Title"
    assert request.canonical_url == url


def test_get_coverstore_url(monkeypatch):
    monkeypatch.delattr(config, "coverstore_url", raising=False)
    assert utils.get_coverstore_url() == "https://covers.openlibrary.org"

    monkeypatch.setattr(config, "coverstore_url", "https://0.0.0.0:80", raising=False)
    assert utils.get_coverstore_url() == "https://0.0.0.0:80"

    # make sure trailing / is always stripped
    monkeypatch.setattr(config, "coverstore_url", "https://0.0.0.0:80/", raising=False)
    assert utils.get_coverstore_url() == "https://0.0.0.0:80"


def test_reformat_html():
    f = utils.reformat_html

    input_string = "<p>This sentence has 32 characters.</p>"
    assert f(input_string, 10) == "This sente..."
    assert f(input_string) == "This sentence has 32 characters."
    assert f(input_string, 5000) == "This sentence has 32 characters."

    multi_line_string = """<p>This sentence has 32 characters.</p>
                           <p>This new sentence has 36 characters.</p>"""
    assert f(multi_line_string) == "This sentence has 32 characters.<br>This new sentence has 36 characters."
    assert f(multi_line_string, 34) == "This sentence has 32 characters.<br>T..."

    assert f("<script>alert('hello')</script>", 34) == "alert(&#39;hello&#39;)"
    assert f("&lt;script&gt;") == "&lt;script&gt;"


def test_markdown_excerpt():
    f = utils.markdown_excerpt

    assert f("") == ""
    assert f(None) == ""
    assert f("A *desert* planet, and [a boy](https://example.com).\n\nSecond paragraph.") == "A desert planet, and a boy. Second paragraph."
    assert f("Tom &amp; Jerry<br><i>Vol. 1</i> <script>alert(1)</script>") == "Tom & Jerry Vol. 1"
    # Cuts at a word boundary, never mid-word, and drops a trailing comma
    assert f("one two, three four", max_length=12) == "one two…"
    assert f("one two three", max_length=13) == "one two three"
    assert f("Intro.\n\n{{Unsafe()}}\n\nEnd.") == "Intro. {{Unsafe()}} End."


class TestFormatUserText:
    @pytest.fixture(autouse=True)
    def unsafe_macro(self, monkeypatch):
        monkeypatch.setitem(macro.codemacros, "Unsafe", lambda arg="": f"<img src=x onerror=alert(1)>{arg}")

    def test_infogami_format_inserts_unsanitized_macro_output(self):
        assert "onerror" in view.format("Intro.\n\n{{Unsafe()}}\n")

    @pytest.mark.parametrize(
        "text",
        [
            "Intro.\n\n{{Unsafe()}}\n",
            'Intro.\n\n{{Unsafe("<b>x</b>")}}\n',
            "Intro.\n\n{{Unsafe(<img src=x onerror=alert(1)>)}}\n",
        ],
    )
    def test_macros_stay_plain_text(self, text):
        html = utils.format_user_text(text)
        assert "onerror" not in html
        assert "{{Unsafe(" in html
        assert "asdfghjjkl" not in html

    def test_markdown_still_renders(self):
        html = utils.format_user_text("A *desert* planet, see https://example.com.\n\nSecond line[^1].\n\n[^1]: A footnote.")
        assert "<em>desert</em>" in html
        assert '<a href="https://example.com"' in html
        assert "A footnote." in html
        assert "<p>Second line" in html

    def test_raw_html_is_sanitized(self):
        assert utils.format_user_text('<b>bold</b><img src="x" onerror="alert(1)">').strip() == '<p><b>bold</b><img src="x"/>\n</p>'

    @pytest.mark.parametrize("text", [None, ""])
    def test_empty(self, text):
        assert utils.format_user_text(text) == ""


def test_strip_accents():
    f = utils.strip_accents
    assert f("Plain ASCII text") == "Plain ASCII text"
    assert f("Des idées napoléoniennes") == "Des idees napoleoniennes"
    # It only modifies Unicode Nonspacing Mark characters:
    assert f("Bokmål : Standard Østnorsk") == "Bokmal : Standard Østnorsk"


class TestConvertIsoToMarcCache:
    @pytest.fixture(autouse=True)
    def language_catalog(self, monkeypatch):
        loader = Mock(
            return_value={
                "eng": web.storage(code="eng", identifiers={"iso_639_1": ["en"]}),
                "fre": web.storage(code="fre", identifiers={"iso_639_1": ["fr"]}),
            }
        )
        monkeypatch.setattr(utils, "get_languages", loader)
        utils.convert_iso_to_marc.cache_clear()
        yield loader
        utils.convert_iso_to_marc.cache_clear()

    def test_unknown_languages_do_not_grow_cache_without_limit(self):
        for index in range(1024):
            assert utils.convert_iso_to_marc(f"unsupported-{index}") is None

        assert utils.convert_iso_to_marc.cache_info().currsize <= 256


def test_get_abbrev_from_full_lang_name(
    mock_site: MockSite,
    monkeypatch,
    add_languages,  # noqa F811
) -> None:
    utils.get_languages.cache_clear()

    monkeypatch.setattr(web, "ctx", web.storage())
    web.ctx.site = mock_site

    mock_site.save(
        {
            "code": "eng",
            "key": "/languages/eng",
            "name": "English",
            "type": {"key": "/type/language"},
            "name_translated": {
                "tg": ["ингилисӣ"],
                "en": ["English"],
                "ay": ["Inlish aru"],
                "pnb": ["انگریزی"],
                "na": ["Dorerin Ingerand"],
            },
        }
    )

    mock_site.save(
        {
            "code": "fre",
            "key": "/languages/fre",
            "name": "French",
            "type": {"key": "/type/language"},
            "name_translated": {
                "ay": ["Inlish aru"],
                "fr": ["anglais"],
                "es": ["spanish"],
            },
        }
    )

    mock_site.save(
        {
            "code": "spa",
            "key": "/languages/spa",
            "name": "Spanish",
            "type": {"key": "/type/language"},
        }
    )

    mock_site.save(
        {
            "code": "por",
            "key": "/languages/por",
            "name": "Portuguese",
            "type": {"key": "/type/language"},
            "name_translated": {
                "en": ["Portuguese", "Portuguese Brazilian"],
            },
        }
    )

    assert utils.get_abbrev_from_full_lang_name("EnGlish") == "eng"
    assert utils.get_abbrev_from_full_lang_name("Dorerin Ingerand") == "eng"
    assert utils.get_abbrev_from_full_lang_name("ингилисӣ") == "eng"
    assert utils.get_abbrev_from_full_lang_name("ингилиси") == "eng"
    assert utils.get_abbrev_from_full_lang_name("Anglais") == "fre"
    assert utils.get_abbrev_from_full_lang_name("Portuguese Brazilian") == "por"

    # See openlibrary/catalog/add_book/tests/conftest.py for imported languages.
    with pytest.raises(utils.LanguageMultipleMatchError):
        utils.get_abbrev_from_full_lang_name("frisian")

    with pytest.raises(utils.LanguageMultipleMatchError):
        utils.get_abbrev_from_full_lang_name("inlish aru")

    with pytest.raises(utils.LanguageMultipleMatchError):
        utils.get_abbrev_from_full_lang_name("Spanish")

    with pytest.raises(utils.LanguageNoMatchError):
        utils.get_abbrev_from_full_lang_name("Missing or non-existent language")


@pytest.mark.parametrize(
    ("loc_pub", "expected"),
    [
        ("", ("", "")),
        ("New York : Random House", ("New York", "Random House")),
        ("[New York] : [Random House]", ("[New York]", "[Random House]")),
        ("Random House,", ("", "Random House")),
        ("[Place of publication not identified]", ("", "[Place of publication not identified]")),
    ],
)
def test_get_colon_only_loc_pub(loc_pub: str, expected: tuple[list[str], list[str]]) -> None:
    # This is a helper function, and its caller,
    # get_location_and_publisher(), replaces certain characters,
    # including "[" and "]".
    result = utils.get_colon_only_loc_pub(loc_pub)
    assert result == expected, f"For {loc_pub}, expected {expected}, but got {result}"


@pytest.mark.parametrize(
    "loc_pub",
    [
        "",  # Empty string
        "[Place of publication not identified]",
        "Place of publication not identified",
    ],
)
def test_empty_get_location_and_publisher(loc_pub: str) -> None:
    assert utils.get_location_and_publisher(loc_pub) == ([], [])


@pytest.mark.parametrize(
    ("loc_pub", "expected"),
    [
        (  # Simple case of "City : Publisher"
            "Sŏul T'ŭkpyŏlsi : [Kimyŏngsa]",
            (
                ["Sŏul T'ŭkpyŏlsi"],  # city
                ["Kimyŏngsa"],  # publisher
            ),
        ),
        (  # No colon case: everything is captured by 'publisher'
            "Funtimes",
            ([], ["Funtimes"]),
        ),
        (  # Multiple locations and one publisher
            "Londres ; [New York] ; Paris : Berlitz Publishing",
            (["Londres", "New York", "Paris"], ["Berlitz Publishing"]),
        ),
        (  # Two locations and two corresponding publishers
            "Paris : Pearson ; San Jose (Calif.) : Adobe",
            (["Paris", "San Jose (Calif.)"], ["Pearson", "Adobe"]),
        ),
        (  # "Pattern" breaker insofar as it has two colons separators in a row
            "London : Wise Publications ; Bury St. Edmunds, Suffolk : Exclusive Distributors : Music Sales Limited",
            (["London"], ["Wise Publications"]),
        ),
        (  # Place of publication not identified
            "[Place of publication not identified] : Pearson",
            ([], ["Pearson"]),
        ),
        (  # Separating place not identified with a comma
            "[Place of publication not identified], BARBOUR PUB INC",
            ([], ["BARBOUR PUB INC"]),
        ),
    ],
)
def test_get_location_and_publisher(loc_pub: str, expected: tuple[list[str], list[str]]) -> None:
    assert utils.get_location_and_publisher(loc_pub) == expected


def test_get_location_and_publisher_bad_type() -> None:
    # Bad input where Python thinks the IA metadata is a Python list
    loc_pub = [
        "Charleston, SC : Monkeypaw Press, LLC",
        "Charleston, SC : [manufactured by CreateSpace]",
    ]
    assert utils.get_location_and_publisher(loc_pub) == ([], [])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("name", "seq", "locale", "expected"),
    [
        ("English", ["apples", "oranges", "pears"], "en", "apples, oranges, and pears"),
        ("Chinese", ["apples", "oranges", "pears"], "zh", "apples、oranges和pears"),
        (
            "non existent locale",
            ["apples", "oranges", "pears"],
            "nope",
            "apples, oranges, and pears",
        ),
    ],
)
def test_commify_list(name: str, seq: Sequence[str], locale: str, expected: str, request_context_fixture) -> None:
    request_context_fixture(lang=locale)
    got = utils.commify_list(seq)
    assert got == expected


def test_get_language_name(add_languages):  # noqa: F811
    # Falls back to name when no name_translated field exists
    assert utils.get_language_name("/languages/fre", "fr") == "French"
    # Returns translated name when available
    assert utils.get_language_name("/languages/ger", "en") == "German"
    # Falls back to name when translation missing for requested language
    assert utils.get_language_name("/languages/ger", "fr") == "Deutsch"


def test_get_lang_tag(add_languages):  # noqa: F811
    # ISO 639-1 when the language record has one, else the MARC code
    assert utils.get_lang_tag(["/languages/spa"], "Cien años de soledad") == "es"
    assert utils.get_lang_tag(["fre"]) == "fre"
    assert utils.get_lang_tag([{"key": "/languages/spa"}]) == "es"
    assert utils.get_lang_tag([web.storage(key="/languages/spa")]) == "es"
    # Only a single declared language qualifies
    assert utils.get_lang_tag([]) is None
    assert utils.get_lang_tag(None) is None
    assert utils.get_lang_tag(["eng", "fre"]) is None
    assert utils.get_lang_tag(["und"]) is None
    assert utils.get_lang_tag(["mul"]) is None
    assert utils.get_lang_tag(['x" onmouseover="alert(1)']) is None
    # A romanized title in a non-Latin-script language keeps the page language
    assert utils.get_lang_tag(["yid"], "Faust: a ṭrageyde in tsṿey ṭeyl") is None
    assert utils.get_lang_tag(["yid"], "פאוסט") == "yid"
    assert utils.get_lang_tag(["yid"]) == "yid"


def test_json_encode():
    assert utils.json_encode({"a": 1, "b": 2}) == '{"a": 1, "b": 2}'
    assert utils.json_encode({"description": "</script><script>alert('xss')</script>"}) == (
        '{"description": "\\u003c/script\\u003e\\u003cscript\\u003ealert(\'xss\')\\u003c/script\\u003e"}'
    )


@pytest.mark.parametrize("legacy", ["missing", "different"])
def test_user_object_uses_current_site(mock_site, monkeypatch, legacy):
    mock_site.quicksave("/people/alice", "/type/user", displayname="Alice")
    if legacy == "missing":
        monkeypatch.delitem(web.ctx, "site")
    else:
        monkeypatch.setitem(web.ctx, "site", Mock())
    assert utils.get_user_object("alice").displayname == "Alice"


@pytest.fixture
def fake_static_url(monkeypatch):
    monkeypatch.setattr("openlibrary.plugins.upstream.code.static_url", lambda p: f"/static/{p}?v=1")


def test_vue_component_html_loads_the_component_and_renders_its_element(fake_static_url):
    assert utils.vue_component_html("MergeUI") == (
        '<script type="module" src="/static/build/components/production/ol-MergeUI.js?v=1"></script><ol-merge-ui></ol-merge-ui>'
    )
    assert '<script type="module" async defer src=' in utils.vue_component_html("MergeUI", async_defer=True)


def test_vue_component_html_attributes_reach_the_component_intact(fake_static_url):
    """Dicts and lists decode with ``JSON.parse(decodeURIComponent(...))``; strings as written."""
    from urllib.parse import unquote

    from lxml import html as lxml_html

    attrs = {"i18n": {"retry": 'Try "again" & <go>'}, "ids": [1, "2"], "jenkins-url": 'https://x/?a=1&b="2"'}

    element = lxml_html.fragment_fromstring(str(utils.vue_component_html("TestingEnvironment", attrs=attrs)), create_parent=True)[1]

    assert element.tag == "ol-testing-environment"
    assert json.loads(unquote(element.get("i18n"))) == attrs["i18n"]
    assert json.loads(unquote(element.get("ids"))) == attrs["ids"]
    assert element.get("jenkins-url") == attrs["jenkins-url"]


def test_render_component_loads_each_component_script_once_per_request(fake_static_url, monkeypatch):
    monkeypatch.setattr(web, "ctx", web.storage())

    first = utils.render_component("HelloWorld", attrs={"a": "1"})
    second = utils.render_component("HelloWorld")

    assert first == utils.vue_component_html("HelloWorld", attrs={"a": "1"})
    assert second == "<ol-hello-world></ol-hello-world>"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.com/", True),
        ("http://example.com/page?q=1", True),
        ("javascript:alert(1)", False),
        ("JavaScript:alert(1)", False),
        (" javascript:alert(1)", False),
        ("java\tscript:alert(1)", False),
        ("data:text/html,x", False),
        ("//example.com/", False),
        ("example.com", False),
        ("https://", False),
        ("", False),
        (None, False),
    ],
)
def test_is_http_url(url, expected):
    assert utils.is_http_url(url) is expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("javascript:alert(1)", True),
        (" JavaScript:alert(1)", True),
        ("java\nscript:alert(1)", True),
        ("data:text/html,x", True),
        ("vbscript:x", True),
        ("https://example.com/", False),
        ("http://example.com/", False),
        ("example.com", False),
        ("/books/OL1M", False),
        ("", False),
        (None, False),
    ],
)
def test_has_unsafe_url_scheme(url, expected):
    assert utils.has_unsafe_url_scheme(url) is expected
