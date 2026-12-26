import pytest
from luqum.parser import parser

from openlibrary.solr.query_utils import (
    EmptyTreeError,
    escape_unknown_fields,
    luqum_parser,
    luqum_remove_child,
    luqum_remove_field,
    luqum_remove_unfielded,
    luqum_replace_child,
    luqum_replace_field,
    luqum_traverse,
    query_dict_to_str,
)


def test_escape_unknown_fields_with_spaced_colons():
    assert escape_unknown_fields("foo : bar baz : qux", {"title"}.__contains__, lower=False) == "foo\\: bar baz\\: qux"


REMOVE_TESTS = {
    "Complete match": ("title:foo", "title:foo", ""),
    "Binary Op Left": ("title:foo OR bar:baz", "bar:baz", "title:foo"),
    "Binary Op Right": ("title:foo OR bar:baz", "title:foo", "bar:baz"),
    "Group": ("(title:foo)", "title:foo", ""),
    "Unary": ("NOT title:foo", "title:foo", ""),
}


@pytest.mark.parametrize(("query", "to_rem", "expected"), REMOVE_TESTS.values(), ids=REMOVE_TESTS.keys())
def test_luqum_remove_child(query: str, to_rem: str, expected: str):
    def fn(query: str, remove: str) -> str:
        q_tree = luqum_parser(query)
        for node, parents in luqum_traverse(q_tree):
            if str(node).strip() == remove:
                try:
                    luqum_remove_child(node, parents)
                except EmptyTreeError:
                    return ""
        return str(q_tree).strip()

    assert fn(query, to_rem) == expected


REPLACE_TESTS = {
    "Complex replace": (
        "title:foo OR id:1",
        "title:foo",
        "(title:foo OR bar:foo)",
        "(title:foo OR bar:foo)OR id:1",
    ),
    "Deeply nested": (
        "title:foo OR (id:1 OR id:2)",
        "id:2",
        "(subject:horror)",
        "title:foo OR (id:1 OR(subject:horror))",
    ),
}


@pytest.mark.parametrize(
    ("query", "to_rep", "rep_with", "expected"),
    REPLACE_TESTS.values(),
    ids=REPLACE_TESTS.keys(),
)
def test_luqum_replace_child(query: str, to_rep: str, rep_with: str, expected: str):
    def fn(query: str, to_replace: str, replace_with: str) -> str:
        q_tree = luqum_parser(query)
        for node, parents in luqum_traverse(q_tree):
            if str(node).strip() == to_replace:
                luqum_replace_child(parents[-1], node, luqum_parser(replace_with))
                break
        return str(q_tree).strip()

    assert fn(query, to_rep, rep_with) == expected


def test_luqum_parser():
    def fn(query: str) -> str:
        return str(luqum_parser(query))

    assert fn("title:foo") == "title:foo"
    assert fn("title:foo bar") == "title:(foo bar)"
    assert fn("title:foo AND bar") == "title:(foo AND bar)"
    assert fn("title:foo AND bar AND by:boo") == "title:(foo AND bar) AND by:boo"
    assert fn("title:foo AND bar AND by:boo blah blah") == "title:(foo AND bar) AND by:(boo blah blah)"
    assert fn("title:foo AND bar AND NOT by:boo") == "title:(foo AND bar) AND NOT by:boo"
    assert fn("title:(foo bar) AND NOT title:blue") == "title:(foo bar) AND NOT title:blue"
    assert fn("no fields here!") == "no fields here!"
    # This is non-ideal
    assert fn("NOT title:foo bar") == "NOT title:foo bar"


def test_luqum_replace_field():
    def replace_work_prefix(string: str):
        return string.partition(".")[2] if string.startswith("work.") else string

    def fn(query: str) -> str:
        q = luqum_parser(query)
        luqum_replace_field(q, replace_work_prefix)
        return str(q)

    assert fn("work.title:Bob") == "title:Bob"
    assert fn("title:Joe") == "title:Joe"
    assert fn("work.title:Bob work.title:OL5M") == "title:Bob title:OL5M"
    assert fn("edition_key:Joe OR work.title:Bob") == "edition_key:Joe OR title:Bob"


def test_luqum_remove_field():
    def fn(query: str) -> str:
        q = luqum_parser(query)
        try:
            luqum_remove_field(q, lambda x: x.startswith("edition."))
            return str(q).strip()
        except EmptyTreeError:
            return "*:*"

    assert fn("edition.title:Bob") == "*:*"
    assert fn("title:Joe") == "title:Joe"
    assert fn("edition.title:Bob edition.title:OL5M") == "*:*"
    assert fn("edition_key:Joe OR edition.title:Bob") == "edition_key:Joe"
    assert fn("edition.title:Joe OR work.title:Bob") == "work.title:Bob"

    # Test brackets
    assert fn("(edition.title:Bob)") == "*:*"
    assert fn("(edition.title:Bob OR edition.title:OL5M)") == "*:*"
    # Note some weirdness with spaces
    assert fn("(edition.title:Bob OR work.title:OL5M)") == "( work.title:OL5M)"
    assert fn("edition.title:Bob OR (work.title:OL5M)") == "(work.title:OL5M)"
    assert fn("edition.title: foo bar bar author: blah") == "author:blah"


REMOVE_UNFIELDED_TESTS = {
    "Fielded only": ("+title:foo", "+title:foo"),
    "Unfielded only": ("foo bar", None),
    "Mixed": ("foo +title:bar", "+title:bar"),
    "Negated unfielded": ("+title:bar -foo", "+title:bar"),
    "Negated fielded": ("foo -title:bar", "-title:bar"),
    "OR with unfielded": ("(foo OR title:bar) +publisher:x", "+publisher:x"),
    "OR fully fielded": ("foo (title:bar OR publisher:x)", "(title:bar OR publisher:x)"),
    "Nested group": ("+(foo +title:bar)", "+(+title:bar)"),
    "Match all": ("*:*", "*:*"),
}


@pytest.mark.parametrize(("query", "expected"), REMOVE_UNFIELDED_TESTS.values(), ids=REMOVE_UNFIELDED_TESTS.keys())
def test_luqum_remove_unfielded(query: str, expected: str | None):
    result = luqum_remove_unfielded(parser.parse(query))
    assert (result if result is None else str(result).strip()) == expected


def test_fully_escape_query_keeps_case_inside_words():
    # "OR" inside a word is not a boolean operator, so it keeps its case.
    assert query_dict_to_str({"publisher_facet": "RAYO VERDE EDITORIAL"}, phrase=True) == 'publisher_facet:"RAYO VERDE EDITORIAL"'
    assert query_dict_to_str({"publisher_facet": "ORBIT"}, phrase=True) == 'publisher_facet:"ORBIT"'
    assert query_dict_to_str({"publisher_facet": "SIMON AND SCHUSTER"}, phrase=True) == 'publisher_facet:"SIMON AND SCHUSTER"'


def test_fully_escape_query_lowercases_standalone_operators():
    # An unquoted operator still becomes lowercase, but only as a whole word.
    assert query_dict_to_str({"title": "foo AND bar"}) == "title:(foo and bar)"
    assert query_dict_to_str({"title": "NORTON AND ORBIT"}) == "title:(NORTON and ORBIT)"
