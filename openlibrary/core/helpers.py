"""Generic helper functions to use in the templates and the webapp."""

import functools
import json
import re
from collections.abc import Callable, Iterable
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit

import babel
import babel.core
import babel.dates
import babel.numbers
import genshi
import genshi.filters
import web
from bs4 import BeautifulSoup

from infogami import config
from infogami.infobase.client import Nothing

# handy utility to parse ISO date strings
from infogami.infobase.utils import parse_datetime
from infogami.utils.view import safeint
from openlibrary.utils.request_context import get_request_lang

if TYPE_CHECKING:
    from babel.core import Locale

# Helper functions that are added to `__all__` are exposed for use in templates
# in /openlibrary/plugins/upstream/utils.py setup()
__all__ = [
    "affiliate_id",
    "bookreader_host",
    "commify",
    "cond",
    "datestr",
    "datetimestr_utc",
    "days_since",
    "extract_year",
    "format_compact",
    "format_date",
    "format_decimal",
    "format_percent",
    "parse_datetime",  # function imported from elsewhere
    "percentage",
    "safeint",  # function imported from elsewhere
    "sanitize",
    "sprintf",
    "texsafe",
    "truncate",
    "urlsafe",
]
__docformat__ = "restructuredtext en"


def sanitize(html: str, encoding: str = "utf8", beautify: bool = True) -> str:
    """Removes unsafe tags and attributes from html and adds
    ``rel="nofollow"`` attribute to all external links.
    Using encoding=None if passing Unicode strings.
    encoding="utf8" matches default format for earlier versions of Genshi
    https://genshi.readthedocs.io/en/latest/upgrade/#upgrading-from-genshi-0-6-x-to-the-development-version
    """

    def get_nofollow(name, event):
        attrs = event[1][1]

        if href := attrs.get("href", ""):
            # add rel=nofollow to all absolute links
            _, host, _, _, _ = urlsplit(href)
            if host:
                return "nofollow"

    try:
        html_stream = genshi.HTML(html, encoding=encoding)

    # except (genshi.ParseError, UnicodeDecodeError, UnicodeError) as e:
    # don't catch Unicode errors so we can tell if we're getting bytes
    except genshi.ParseError:
        # Bad html. Tidy it up using BeautifulSoup
        if beautify:
            html = str(BeautifulSoup(html, "lxml"))
            # Avoid infinite recursion by disabling beautify on the next call
            return sanitize(html, encoding=encoding, beautify=False)
        else:
            raise

    stream = html_stream | genshi.filters.HTMLSanitizer() | genshi.filters.Transformer("//a").attr("rel", get_nofollow)
    return cast(str, stream.render())


class NothingEncoder(json.JSONEncoder):
    def default(self, obj):
        """Custom JSON encoder for handling Nothing values.

        Returns None if a value is a Nothing object. Otherwise,
        encode values using the default JSON encoder.
        """
        if isinstance(obj, Nothing):
            return None
        if isinstance(obj, date):
            return obj.isoformat()
        return super().default(obj)


def safesort(iterable: Iterable, key: Callable | None = None, reverse: bool = False) -> list:
    """Sorts heterogeneous of objects without raising errors.

    Sorting heterogeneous objects sometimes causes error. For example,
    datetime and Nones don't go well together. This function takes special
    care to make that work.
    """
    key = key or (lambda x: x)

    def safekey(x):
        k = key(x)
        return (k.__class__.__name__, k)

    return sorted(iterable, key=safekey, reverse=reverse)


def days_since(then: datetime, now: datetime | None = None) -> int:
    delta = then - (now or datetime.now())
    return abs(delta.days)


# The code point of zero in each numbering system that is some site language's default (CLDR).
# Babel puts separators in the locale's style but always writes the digits 0-9.
ZERO_DIGITS = {"beng": 0x09E6, "deva": 0x0966, "mymr": 0x1040}


def localize_digits(text: str, lang: str) -> str:
    """Write the digits in ``text`` the way ``lang`` does by default: "1,234" is "১,২৩৪" in Bengali."""
    zero = ZERO_DIGITS.get(_get_babel_locale(lang).default_numbering_system)
    return text.translate({ord("0") + i: zero + i for i in range(10)}) if zero else text


def datestr(
    then: datetime,
    now: datetime | None = None,
    lang: str | None = None,
    relative: bool = True,
) -> str:
    """Internationalized version of web.datestr."""
    lang = lang or get_request_lang()
    if relative:
        if now is None:
            now = datetime.now()
        delta = then - now
        if abs(delta.days) < 4:  # Threshold from web.py
            return localize_digits(babel.dates.format_timedelta(delta, add_direction=True, locale=_get_babel_locale(lang)), lang)
    return format_date(then, lang=lang)


def datetimestr_utc(then):
    return then.strftime("%Y-%m-%dT%H:%M:%SZ")


def format_date(date: datetime | None, lang: str | None = None, format: str = "long") -> str:
    """``format`` is a Babel width: "long" is "November 3, 2026", "medium" "Nov 3, 2026" in English."""
    lang = lang or get_request_lang()
    locale = _get_babel_locale(lang)
    return localize_digits(babel.dates.format_date(date, format=format, locale=locale), lang)


def _get_babel_locale(lang: str) -> Locale:
    try:
        return babel.Locale(lang)
    except babel.core.UnknownLocaleError:
        return babel.Locale("en")


def sprintf(s, *a, **kw):
    """Handy utility for string replacements.

    >>> sprintf('hello %s', 'python')
    'hello python'
    >>> sprintf('hello %(name)s', name='python')
    'hello python'
    """
    if args := kw or a:
        return s % args
    else:
        return s


def cond(pred: Any, true_value: Any, false_value: Any = "") -> Any:
    """Lisp style cond function.

    Hanly to use instead of if-else expression.
    """
    return true_value if pred else false_value


def commify(number, lang=None):
    """localized version of web.commify"""
    try:
        lang = lang or get_request_lang()
        return localize_digits(babel.numbers.format_decimal(int(number), locale=lang), lang)
    except Exception:
        return str(number)


def format_decimal(number, decimal_places=1, lang=None):
    """Locale-aware decimal number formatting."""
    try:
        lang = lang or get_request_lang()
        fmt = "#,##0." + "0" * decimal_places
        return localize_digits(babel.numbers.format_decimal(number, format=fmt, locale=lang), lang)
    except Exception:
        return str(round(number, decimal_places))


def format_compact(number: int, lang: str | None = None) -> str:
    """1234 is "1.2K" in English and "1,2 mil" in Spanish. A decimal is kept only after a single digit: "96K", not "96.4K"."""
    lang = lang or get_request_lang()
    locale = _get_babel_locale(lang)

    def compact(fraction_digits: int) -> str:
        return babel.numbers.format_compact_decimal(number, format_type="short", locale=locale, fraction_digits=fraction_digits)

    text = compact(0)
    # German and others have no short form for thousands, and Babel then leaves out the separators.
    if text.isdecimal():
        return commify(number, lang)
    # Languages group differently (Marathi has lakhs), so the digits are counted in the result.
    if sum(c.isdecimal() for c in text) == 1:
        text = compact(1)
    return localize_digits(text, lang)


def format_percent(fraction: float, decimal_places: int = 1, lang: str | None = None) -> str:
    """0.125 is "12.5%" in English and "12,5 %" in Spanish."""
    lang = lang or get_request_lang()
    locale = _get_babel_locale(lang)
    pattern = re.sub(r"0(?=\D*$)", "0" + ("." + "0" * decimal_places if decimal_places else ""), locale.percent_formats[None].pattern, count=1)
    return localize_digits(babel.numbers.format_percent(fraction, format=pattern, locale=locale), lang)


def truncate(text: str, limit: int) -> str:
    """Truncate text and add ellipses if it longer than specified limit."""
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return text[:limit] + "..."


def urlsafe(path: str) -> str:
    """Replaces the unsafe chars from path with underscores."""
    safe = _get_safepath_re().sub("_", path).strip("_")[:100]
    # "." and ".." are dot-segments: a browser resolves "/works/OL1W/.." to
    # "/works", so a work titled ".." could never be reached (#6856). Percent-encoding
    # doesn't help, since "%2E%2E" is a dot-segment too.
    if safe in (".", ".."):
        return "_"
    return safe


@functools.cache
def _get_safepath_re():
    """Make regular expression that matches all unsafe chars."""
    # unsafe chars according to RFC 2396
    reserved = ";/?:@&=+$,"
    delims = '<>#%"'
    unwise = "{}|\\^[]`"
    space = " \n\r"

    unsafe = reserved + delims + unwise + space
    pattern = "[%s]+" % "".join(re.escape(c) for c in unsafe)
    return re.compile(pattern)


_texsafe_map = {
    '"': r"\textquotedbl{}",
    "#": r"\#",
    "$": r"\$",
    "%": r"\%",
    "&": r"\&",
    "<": r"\textless{}",
    ">": r"\textgreater{}",
    "\\": r"\textbackslash{}",
    "^": r"\^{}",
    "_": r"\_{}",
    "{": r"\{",
    "}": r"\}",
    "|": r"\textbar{}",
    "~": r"\~{}",
}

_texsafe_re = None


def texsafe(text):
    """Escapes the special characters in the given text for using it in tex type setting.

    Tex (or Latex) uses some characters in the ascii character range for
    special notations. These characters must be escaped when occur in the
    regular text. This function escapes those special characters.

    The list of special characters and the latex command to typeset them can
    be found in `The Comprehensive LaTeX Symbol List`_.

    .. _The Comprehensive LaTeX Symbol List: http://www.ctan.org/tex-archive/info/symbols/comprehensive/symbols-a4.pdf
    """
    global _texsafe_re
    if _texsafe_re is None:
        pattern = "[%s]" % re.escape("".join(list(_texsafe_map)))
        _texsafe_re = re.compile(pattern)

    return _texsafe_re.sub(lambda m: _texsafe_map[m.group(0)], text)


def percentage(value, total):
    """Computes percentage.

    >>> percentage(1, 10)
    10.0
    >>> percentage(0, 0)
    0.0
    """
    return (value * 100.0) / total if total else 0.0


def uniq(values, key=None):
    """Returns the unique entries from the given values in the original order.

    The value of the optional `key` parameter should be a function that takes
    a single argument and returns a key to test the uniqueness.
    """
    key = key or (lambda x: x)
    s = set()
    result = []
    for v in values:
        k = key(v)
        if k not in s:
            s.add(k)
            result.append(v)
    return result


AFFILIATE_IDS = {
    "amazon": "internetarchi-20",
    "betterworldbooks": "8196539",
    "bookshop-org": "3112",
}


def affiliate_id(affiliate):
    return AFFILIATE_IDS.get(affiliate, "")


def bookreader_host() -> str:
    return config.get("bookreader_host", "")


def private_collections() -> list[str]:
    """Collections which are lendable but should not be linked from OL
    TODO: Remove when we can handle institutional books"""
    return ["georgetown-university-law-library-rr"]


def private_collection_in(collections: list[str]) -> bool:
    return any(x in private_collections() for x in collections)


def extract_year(input: str, int_only: bool = True) -> str:
    """Extracts the year from an author's birth or death date."""
    if int_only:
        pattern = r"\d{4}"
    else:
        pattern = r"[0-9xX?]{4}"

    if result := re.search(pattern, input):
        return result.group()

    return ""


@functools.cache
def get_author_exclusions() -> frozenset[str]:
    """Returns the set of excluded author keys from config.

    Reads ``author_exclusions`` from openlibrary.yml (a list of full author keys
    such as ``["/authors/OL123A"]``).  Initialized once per process since
    config is static per-deploy; a restart is required to pick up changes.
    """
    return frozenset(config.get("author_exclusions") or [])


def is_exclusion(thing) -> bool:
    """Returns True if *thing* should be excluded from public view.

    A thing is excluded when it is an author whose key is in the
    ``author_exclusions`` config list, or when it is a book/work whose
    first resolvable author is in that list.
    """
    if not thing or not thing.key:
        return False
    try:
        _, _type, _ = thing.key.split("/")
    except ValueError:
        return False
    exclusions = get_author_exclusions()
    if _type == "authors":
        return thing.key in exclusions
    elif _type in ("books", "works"):
        for a in thing.get("authors") or []:
            akey = getattr(a, "key", None) or getattr(getattr(a, "author", None), "key", None)
            if akey:
                return akey in exclusions
    return False


def _get_helpers():
    _globals = globals()
    return web.storage((k, _globals[k]) for k in __all__)


# This must be at the end of this module
helpers = _get_helpers()
