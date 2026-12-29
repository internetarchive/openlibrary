from datetime import datetime

import pytest
import web

from openlibrary.core import helpers as h
from openlibrary.mocks.mock_infobase import MockSite


def _load_fake_context():
    app = web.application()
    env = {
        "PATH_INFO": "/",
        "HTTP_METHOD": "GET",
    }
    app.load(env)


def _monkeypatch_web(monkeypatch):
    monkeypatch.setattr(web, "ctx", web.storage(x=1))
    monkeypatch.setattr(web.webapi, "ctx", web.ctx)

    _load_fake_context()
    web.ctx.lang = "en"
    web.ctx.site = MockSite()


def test_sanitize():
    # plain html should pass through
    assert h.sanitize("hello") == "hello"
    assert h.sanitize("<p>hello</p>") == "<p>hello</p>"

    # broken html must be corrected
    assert h.sanitize("<p>hello") == "<p>hello</p>"

    # css class is fine
    assert h.sanitize('<p class="foo">hello</p>') == '<p class="foo">hello</p>'

    # style attribute must be stripped
    assert h.sanitize('<p style="color: red">hello</p>') == "<p>hello</p>"

    # style tags must be stripped
    assert h.sanitize('<style type="text/css">p{color: red;}</style><p>hello</p>') == "<p>hello</p>"

    # script tags must be stripped
    assert h.sanitize('<script>alert("dhoom")</script>hello') == "hello"

    # rel="nofollow" must be added absolute links
    assert h.sanitize('<a href="https://example.com">hello</a>') == '<a href="https://example.com" rel="nofollow">hello</a>'
    # relative links should pass through
    assert h.sanitize('<a href="relpath">hello</a>') == '<a href="relpath">hello</a>'


def test_safesort():

    y2000 = datetime(2000, 1, 1)
    y2005 = datetime(2005, 1, 1)
    y2010 = datetime(2010, 1, 1)

    assert h.safesort([y2005, y2010, y2000, None]) == [None, y2000, y2005, y2010]
    assert h.safesort([y2005, y2010, y2000, None], reverse=True) == [
        y2010,
        y2005,
        y2000,
        None,
    ]

    assert h.safesort([[y2005], [None]], key=lambda x: x[0]) == [[None], [y2005]]


def test_datestr(monkeypatch):

    then = datetime(2010, 1, 1, 0, 0, 0)

    _monkeypatch_web(monkeypatch)
    # assert h.datestr(then, datetime(2010, 1, 1, 0, 0, 0, 10)) == u"just moments ago"
    assert h.datestr(then, datetime(2010, 1, 1, 0, 0, 1)) == "1 second ago"
    assert h.datestr(then, datetime(2010, 1, 1, 0, 0, 9)) == "9 seconds ago"

    assert h.datestr(then, datetime(2010, 1, 1, 0, 1, 1)) == "1 minute ago"
    assert h.datestr(then, datetime(2010, 1, 1, 0, 9, 1)) == "9 minutes ago"

    assert h.datestr(then, datetime(2010, 1, 1, 1, 0, 1)) == "1 hour ago"
    assert h.datestr(then, datetime(2010, 1, 1, 9, 0, 1)) == "9 hours ago"

    assert h.datestr(then, datetime(2010, 1, 2, 0, 0, 1)) == "1 day ago"

    assert h.datestr(then, datetime(2010, 1, 9, 0, 0, 1)) == "January 1, 2010"
    assert h.datestr(then, datetime(2010, 1, 9, 0, 0, 1), lang="fr") == "1 janvier 2010"


def test_sprintf():
    assert h.sprintf("hello %s", "python") == "hello python"
    assert h.sprintf("hello %(name)s", name="python") == "hello python"


def test_commify():
    assert h.commify(123) == "123"
    assert h.commify(1234) == "1,234"
    assert h.commify(1234567) == "1,234,567"

    assert h.commify(123, lang="te") == "123"
    assert h.commify(1234, lang="te") == "1,234"
    assert h.commify(1234567, lang="te") == "12,34,567"


def test_numbers_and_dates_use_the_language_s_digits():
    assert h.commify(1234567, lang="bn") == "১২,৩৪,৫৬৭"
    assert h.commify(1234, lang="mr") == "१,२३४"
    assert h.commify(1234, lang="my") == "၁,၂၃၄"
    assert h.format_decimal(4.5, lang="ne") == "४.५"
    assert h.format_percent(0.125, lang="bn") == "১২.৫%"
    assert h.format_date(datetime(2026, 12, 21), lang="mr") == "२१ डिसेंबर, २०२६"
    assert h.datestr(datetime(2026, 12, 21), now=datetime(2026, 12, 21, 0, 5), lang="bn") == "৫ মিনিট আগে"


def test_format_percent():
    assert h.format_percent(0.125, lang="en") == "12.5%"
    assert h.format_percent(0.5, lang="en") == "50.0%"
    assert h.format_percent(0.5, 0, lang="en") == "50%"
    assert h.format_percent(0.125, lang="es") == "12,5\N{NO-BREAK SPACE}%"
    assert h.format_percent(0.125, lang="tr") == "%12,5"


def test_format_compact():
    assert h.format_compact(1234, lang="en") == "1.2K"
    assert h.format_compact(1000, lang="en") == "1K"
    assert h.format_compact(1040, lang="en") == "1K"
    assert h.format_compact(1_000_000, lang="en") == "1M"
    assert h.format_compact(96400, lang="es") == "96\N{NO-BREAK SPACE}mil"
    assert h.format_compact(96400, lang="de") == "96.400"
    assert h.format_compact(186_000, lang="mr") == "१.९\N{NO-BREAK SPACE}लाख"


def test_extract_year():
    assert h.extract_year("1980") == "1980"
    assert h.extract_year("2005-03-14") == "2005"
    assert h.extract_year("7 Dec 1999") == "1999"

    assert h.extract_year("19xx", int_only=False) == "19xx"
    assert h.extract_year("6 Jan 19??", int_only=False) == "19??"
    assert h.extract_year("Year 20XX", int_only=False) == "20XX"

    assert h.extract_year("No year here") == ""
    assert h.extract_year("Year 123", int_only=False) == ""


def test_truncate():
    assert h.truncate("hello", 6) == "hello"
    assert h.truncate("hello", 5) == "hello"
    assert h.truncate("hello", 4) == "hell..."


def test_urlsafe():
    assert h.urlsafe("a b") == "a_b"
    assert h.urlsafe("a?b") == "a_b"
    assert h.urlsafe("a?&b") == "a_b"

    assert h.urlsafe("?a") == "a"
    assert h.urlsafe("a?") == "a"


@pytest.mark.parametrize("title", ["..", ".", " .. ", "?..", "../"])
def test_urlsafe_never_returns_a_dot_segment(title):
    # "/works/OL1W/.." resolves to "/works" in the browser (#6856).
    assert h.urlsafe(title) == "_"


@pytest.mark.parametrize(("title", "expected"), [("...", "..."), ("..a", "..a"), ("a..", "a.."), ("a.b", "a.b")])
def test_urlsafe_keeps_dots_that_are_not_a_dot_segment(title, expected):
    assert h.urlsafe(title) == expected


def test_texsafe():
    assert h.texsafe("hello") == r"hello"
    assert h.texsafe("a_b") == r"a\_{}b"
    assert h.texsafe("a < b") == r"a \textless{} b"


def test_percentage():
    assert h.percentage(1, 10) == 10.0
    assert h.percentage(0, 0) == 0
