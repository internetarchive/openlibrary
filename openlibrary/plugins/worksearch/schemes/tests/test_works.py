from unittest.mock import patch

import pytest
import web

from openlibrary.plugins.worksearch.schemes import InvalidSearchQueryError
from openlibrary.plugins.worksearch.schemes.works import WorkSearchScheme
from openlibrary.solr.query_utils import luqum_parser

pytestmark = pytest.mark.usefixtures("request_context_fixture")


# {'Test name': ('query', fields[])}
QUERY_PARSER_TESTS = {
    "No fields": ("query here", "query here"),
    "Misc": (
        "title:(Holidays are Hell) authors:(Kim Harrison) OR authors:(Lynsay Sands)",
        "alternative_title:(Holidays are Hell) author_name:(Kim Harrison) OR author_name:(Lynsay Sands)",
    ),
    "Author field": (
        "food rules author:pollan",
        "food rules author_name:pollan",
    ),
    "Invalid dashes": (
        "foo foo bar -",
        "foo foo bar \\-",
    ),
    "Field aliases": (
        "title:food rules by:pollan",
        "alternative_title:(food rules) author_name:pollan",
    ),
    "Fields are case-insensitive aliases": (
        "food rules By:pollan",
        "food rules author_name:pollan",
    ),
    "Spaces after fields": (
        'title: "Harry Potter"',
        'alternative_title:"Harry Potter"',
    ),
    "Quotes": (
        'title:"food rules" author:pollan',
        'alternative_title:"food rules" author_name:pollan',
    ),
    "Unmatched double-quote": (
        'title:Compilation Group for the "History of Modern China',
        'title\\:Compilation Group for the \\"History of Modern China',
    ),
    "Leading text": (
        "query here title:food rules author:pollan",
        "query here alternative_title:(food rules) author_name:pollan",
    ),
    "Colons in query": (
        "flatland:a romance of many dimensions",
        "flatland\\:a romance of many dimensions",
    ),
    "Spaced colons in query": (
        "flatland : a romance of many dimensions",
        "flatland\\: a romance of many dimensions",
    ),
    "Colons in field": (
        "title:flatland:a romance of many dimensions",
        "alternative_title:(flatland\\:a romance of many dimensions)",
    ),
    "Operators": (
        "authors:Kim Harrison OR authors:Lynsay Sands",
        "author_name:(Kim Harrison) OR author_name:(Lynsay Sands)",
    ),
    "ISBN-like": (
        "978-0-06-093546-7",
        "isbn:(9780060935467)",
    ),
    "Normalizes ISBN": (
        "isbn:978-0-06-093546-7",
        "isbn:9780060935467",
    ),
    "Normalizes uppercase ISBN field": (
        "ISBN:978-0-06-093546-7",
        "isbn:9780060935467",
    ),
    "Does not normalize ISBN stars": (
        "isbn:979*",
        "isbn:979*",
    ),
    # LCCs
    "LCC: quotes added if space present": (
        "lcc:NC760 .B2813 2004",
        'lcc:"NC-0760.00000000.B2813 2004"',
    ),
    "LCC: uppercase field normalized": (
        "LCC:NC760 .B2813 2004",
        'lcc:"NC-0760.00000000.B2813 2004"',
    ),
    "LCC: star added if no space": (
        "lcc:NC760 .B2813",
        "lcc:NC-0760.00000000.B2813*",
    ),
    "LCC: Noise left as is": (
        "lcc:good evening",
        "lcc:(good evening)",
    ),
    "LCC: range": (
        "lcc:[NC1 TO NC1000]",
        "lcc:[NC-0001.00000000 TO NC-1000.00000000]",
    ),
    "LCC: range, open end": ("lcc:[NC1 TO *]", "lcc:[NC-0001.00000000 TO *]"),
    "LCC: range, quoted bounds": ('lcc:["NC1" TO "NC5"]', "lcc:[NC-0001.00000000 TO NC-0005.00000000]"),
    "LCC: range, bound with a space": (
        'lcc:["TN760 .E98 2001" TO TN761]',
        'lcc:["TN-0760.00000000.E98 2001" TO TN-0761.00000000]',
    ),
    "LCC: range, apostrophes as separators": (
        "lcc_sort:TN* AND lcc_sort:[* TO TN'760'E98'2000zzzzz]",
        'lcc_sort:TN* AND lcc_sort:[* TO "TN-0760.00000000.E98 2000zzzzz"]',
    ),
    "LCC: apostrophes as separators": ("lcc:TN'760'E98'2001", 'lcc:"TN-0760.00000000.E98 2001"'),
    "LCC: escaped paren": ("lcc:NC1\\(a", 'lcc:"NC-0001.00000000 (a"'),
    "LCC: escaped quote in a phrase": ('lcc:"NC1 \\"a"', 'lcc:"NC-0001.00000000 \\"a"'),
    "LCC: prefix, apostrophes as separators": ("lcc:TN'760'E98'19*", "lcc:TN-0760.00000000.E98\\ 19*"),
    "LCC: prefix": (
        "lcc:NC76.B2813*",
        "lcc:NC-0076.00000000.B2813*",
    ),
    "LCC: suffix": (
        "lcc:*B2813",
        "lcc:*B2813",
    ),
    "LCC: multi-star without prefix": (
        "lcc:*B2813*",
        "lcc:*B2813*",
    ),
    "LCC: multi-star with prefix": (
        "lcc:NC76*B2813*",
        "lcc:NC-0076*B2813*",
    ),
    "LCC: quotes preserved": (
        'lcc:"NC760 .B2813"',
        'lcc:"NC-0760.00000000.B2813"',
    ),
    # DDCs
    "DDC: simple": ("ddc:65.8", "ddc:065.8"),
    "DDC: integer, no padding needed": ("ddc:658", "ddc:658"),
    "DDC: range": ("ddc:[61 TO 65]", "ddc:[061 TO 065]"),
    "DDC: range, open end": ("ddc:[23.23 TO *]", "ddc:[023.23 TO *]"),
    "DDC: wildcard": ("ddc:23.45*", "ddc:023.45*"),
    "DDC: wildcard integer": ("ddc:2*", "ddc:2*"),
    "DDC: ddc_sort": ("ddc_sort:65.8", "ddc_sort:065.8"),
    "DDC: quotes preserved": ('ddc:"65.8"', 'ddc:"065.8"'),
    "DDC: uppercase field normalized": ("DDC:65.8", "ddc:065.8"),
    "Normalizes cased id_ field": ("ID_GOODREADS:123", "id_goodreads:123"),
    "Normalizes cased edition. prefixed field": ("Edition.Publisher:Harper", "edition.publisher:Harper"),
    "Uppercase alias resolved": ("AUTHOR:Twain", "author_name:Twain"),
    "Negated uppercase ISBN": ("-ISBN:978-0-06-093546-7", "-isbn:9780060935467"),
    "Grouped mixed-case fields": ("(ISBN:9780060935467 OR LCC:PS1303)", "(isbn:9780060935467 OR lcc:PS-1303.00000000)"),
    "Uppercase LCC range": ("LCC:[PS1 TO PS2]", "lcc:[PS-0001.00000000 TO PS-0002.00000000]"),
    "Unknown cased field still escaped": ("Foo:bar", "Foo\\:bar"),
    "Cased field after *:*": ("*:* AND ISBN:123", "*\\:* AND isbn:123"),
    "Prefixed alias only lowercased": ("Work.Title:foo", "work.title:foo"),
    "Unknown field after OR": ("tolkien OR the:hobbit", "tolkien OR the\\:hobbit"),
    "Unknown field after NOT": ("tolkien NOT the:hobbit", "tolkien NOT the\\:hobbit"),
    "Unknown field after AND": ("tolkien AND the:hobbit", "tolkien AND the\\:hobbit"),
    "Unknown field after a word": ("tolkien the:hobbit", "tolkien the\\:hobbit"),
    "Known title alias": ("tolkien title:hobbit", "tolkien alternative_title:hobbit"),
    "Known title alias after AND": ("tolkien AND title:hobbit", "tolkien AND alternative_title:hobbit"),
    "Multiple spaced colons": ("foo : bar baz : qux", "foo\\: bar baz\\: qux"),
    "Unknown field with quoted value after AND": ('tolkien AND the:"hobbit"', 'tolkien AND the\\:"hobbit"'),
    "Unknown field with grouped value after AND": ("tolkien AND the:(hobbit OR rings)", "tolkien AND the\\:(hobbit OR rings)"),
    "Unknown field nested in an unknown field's group": ("foo:(a AND bar:baz)", "foo\\:(a AND bar\\:baz)"),
    "Unknown field after AND inside parens": ("(tolkien AND the:hobbit)", "(tolkien AND the\\:hobbit)"),
    "Unknown field after AND with tabs": ("tolkien\tAND\tthe:hobbit", "tolkien\tAND\tthe\\:hobbit"),
    "Unknown field after AND with extra spaces": ("tolkien AND    the:hobbit", "tolkien AND    the\\:hobbit"),
    "Several unknown fields after operators": ("a AND foo:bar OR b NOT c:d", "a AND foo\\:bar OR b NOT c\\:d"),
    "Escaped slash kept after AND": ("tolkien AND the:/works/OL1W", "tolkien AND the\\:\\/works\\/OL1W"),
    "Escaped paren kept after AND": ("tolkien AND the:\\(hobbit\\)", "tolkien AND the\\:\\(hobbit\\)"),
    "Unknown field after spaced colon and AND": ("foo : bar AND baz:qux", "foo\\: bar AND baz\\:qux"),
}


@pytest.mark.parametrize(
    ("query", "parsed_query"),
    QUERY_PARSER_TESTS.values(),
    ids=QUERY_PARSER_TESTS.keys(),
)
def test_process_user_query(query, parsed_query):
    s = WorkSearchScheme()
    assert s.process_user_query(query) == parsed_query
    # q_to_solr_params() parses the processed query again
    luqum_parser(parsed_query)


@pytest.mark.parametrize(
    ("query", "bad_bound"),
    [
        ("lcc:[1 TO 5]", "1"),
        ("lcc:[NC1 TO 5]", "5"),
        ("lcc_sort:[A TO 5]", "5"),
        ("-lcc:[* TO 5]", "5"),
        ("title:foo AND LCC:{1 TO NC5}", "1"),
    ],
)
def test_process_user_query_rejects_invalid_lcc_range(query: str, bad_bound: str):
    with pytest.raises(InvalidSearchQueryError, match=f": {bad_bound}$"):
        WorkSearchScheme().process_user_query(query)


EDITION_KEY_TESTS = {
    "edition_key:OL123M": '+key:"/books/OL123M"',
    'edition_key:"OL123M"': '+key:"/books/OL123M"',
    'edition_key:"/books/OL123M"': '+key:"/books/OL123M"',
    "edition_key:(OL123M)": '+key:("/books/OL123M")',
    "edition_key:(OL123M OR OL456M)": '+key:("/books/OL123M" OR "/books/OL456M")',
}


@pytest.mark.parametrize(("query", "edQuery"), EDITION_KEY_TESTS.items())
def test_q_to_solr_params_edition_key(query, edQuery):
    web.ctx.lang = "en"
    s = WorkSearchScheme()

    with patch("openlibrary.plugins.worksearch.schemes.works.convert_iso_to_marc") as mock_fn:
        mock_fn.return_value = "eng"
        params = s.q_to_solr_params(query, {"editions:[subquery]"}, [])
    params_d = dict(params)
    assert params_d["userWorkQuery"] == query
    assert params_d["userEdQuery"] == edQuery


EDITION_FILTER_TESTS = {
    # Unfielded terms already have to match the work, possibly on work-only fields like subject
    "Unfielded only": ("fantasy", None),
    "Work-only field": ("subject:fantasy", None),
    "Edition field": ("fantasy publisher:harper", "+publisher:harper"),
    "OR with unfielded": ("fantasy OR publisher:harper", None),
}


@pytest.mark.parametrize(("query", "ed_filter_q"), EDITION_FILTER_TESTS.values(), ids=EDITION_FILTER_TESTS.keys())
def test_q_to_solr_params_edition_filter(query, ed_filter_q):
    web.ctx.lang = "en"
    s = WorkSearchScheme()

    with patch("openlibrary.plugins.worksearch.schemes.works.convert_iso_to_marc") as mock_fn:
        mock_fn.return_value = "eng"
        params = s.q_to_solr_params(query, {"editions:[subquery]"}, [])
    params_d = dict(params)
    assert params_d.get("userEdFilterQuery") == ed_filter_q
    # Only fielded edition clauses may stop a work from matching
    assert ("{!parent" in params_d["q"]) == (ed_filter_q is not None)


def test_cover_dimensions_fetched_for_works_and_editions():
    """Cover dimensions must reach both the work `fl` and the editions subquery,
    since the search result macro reads them off the selected edition."""
    web.ctx.lang = "en"
    s = WorkSearchScheme()
    assert {"cover_width", "cover_height"} <= s.default_fetched_fields

    solr_fields = (s.default_fetched_fields | {"editions:[subquery]"}) - {"editions"}
    with patch("openlibrary.plugins.worksearch.schemes.works.convert_iso_to_marc") as mock_fn:
        mock_fn.return_value = "eng"
        params = s.q_to_solr_params("harry potter", solr_fields, [])
    editions_fl = dict(params)["editions.fl"].split(",")
    assert "cover_width" in editions_fl
    assert "cover_height" in editions_fl


def test_q_to_solr_params_local_params_fq_not_rewritten_for_editions():
    """A local-params fq (e.g. {!terms f=key}...) isn't a field:value facet filter and shouldn't be parsed as one for the editions subquery."""
    web.ctx.lang = "en"
    s = WorkSearchScheme()

    with patch("openlibrary.plugins.worksearch.schemes.works.convert_iso_to_marc") as mock_fn:
        mock_fn.return_value = "eng"
        params = s.q_to_solr_params(
            "*:*",
            {"editions:[subquery]"},
            [("fq", "{!terms f=key}/works/OL192489W")],
        )
    editions_fq_values = [v for k, v in params if k == "editions.fq"]
    assert not any("OL192489W" in v for v in editions_fq_values)


@pytest.mark.parametrize(
    "params",
    [
        {"isbn": "foo bar)"},
        {"isbn": "("},
        {"isbn": ""},
        {"title": ""},
        {"publisher": "   "},
        {"author": ""},
        {"subject": ["", "Fiction"]},
    ],
)
def test_build_q_from_params_is_parseable(params):
    if q := WorkSearchScheme().build_q_from_params(params):
        luqum_parser(q)


def test_build_q_from_params_skips_blank_values():
    assert WorkSearchScheme().build_q_from_params({"title": "", "isbn": " ", "subject": ["", "Fiction"]}) == "subject:(Fiction)"


@pytest.mark.parametrize("param", sorted(WorkSearchScheme.public_api_params - {"author", "isbn"}))
def test_build_q_from_params_searches_same_field_as_q(param):
    """`/search.json?title=foo` and `/search.json?q=title:(foo)` must run the same query."""
    s = WorkSearchScheme()
    assert s.build_q_from_params({param: "foo: bar's"}) == s.process_user_query(f"{param}:(foo\\: bar\\'s)")


def test_title_param_searches_edition_titles():
    web.ctx.lang = "en"
    s = WorkSearchScheme()
    q = s.build_q_from_params({"title": "Sapiens: A Brief History"})
    with patch("openlibrary.plugins.worksearch.schemes.works.convert_iso_to_marc") as mock_fn:
        mock_fn.return_value = "eng"
        params = dict(s.q_to_solr_params(q, {"editions:[subquery]"}, []))
    assert params["userWorkQuery"] == "alternative_title:(Sapiens\\: A Brief History)"
    assert params["userEdFilterQuery"] == "+alternative_title:(Sapiens\\: A Brief History)"


@pytest.mark.parametrize("query", ["   ", "\t\n "])
def test_process_user_query_blank(query):
    assert WorkSearchScheme().process_user_query(query) == ""
