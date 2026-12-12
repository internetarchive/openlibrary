import copy

import pytest

from openlibrary.core.legacy_docs import normalize

EDITION = {
    "key": "/books/OL1M",
    "type": {"key": "/type/edition"},
    "title_prefix": "The ",
    "title": "Hobbit",
    "authors": [{"key": "/a/OL1A"}],
    "languages": [{"key": "/l/eng"}],
    "table_of_contents": ["Preface", {"value": "Chapter One"}],
}
WORK = {
    "key": "/works/OL1W",
    "type": {"key": "/type/work"},
    "authors": [{"author": {"key": "/a/OL1A"}, "type": {"key": "/type/author_role"}}, {"type": {"key": "/type/author_role"}}],
}
LIST = {"key": "/people/a/lists/OL1L", "type": {"key": "/type/list"}, "seeds": [{"key": "/b/OL1M"}, "subject:fiction"]}


@pytest.mark.parametrize(
    ("key", "doc", "expected"),
    [
        (
            "/books/OL1M",
            EDITION,
            {
                "key": "/books/OL1M",
                "type": {"key": "/type/edition"},
                "title": "The Hobbit",
                "authors": [{"key": "/authors/OL1A"}],
                "languages": [{"key": "/languages/eng"}],
                "table_of_contents": [
                    {"level": 0, "label": "", "title": "Preface", "pagenum": ""},
                    {"level": 0, "label": "", "title": "Chapter One", "pagenum": ""},
                ],
            },
        ),
        (
            "/works/OL1W",
            WORK,
            {"key": "/works/OL1W", "type": {"key": "/type/work"}, "authors": [{"author": {"key": "/authors/OL1A"}, "type": {"key": "/type/author_role"}}]},
        ),
        ("/people/a/lists/OL1L", LIST, {**LIST, "seeds": [{"key": "/books/OL1M"}, "subject:fiction"]}),
    ],
)
def test_normalize_matches_the_sync_read_path_and_is_idempotent(key, doc, expected):
    once = normalize(key, copy.deepcopy(doc))
    assert once == expected
    assert normalize(key, copy.deepcopy(once)) == expected


def test_only_editions_get_their_table_of_contents_fixed():
    doc = {"key": "/works/OL1W", "type": {"key": "/type/work"}, "table_of_contents": ["Preface"]}
    assert normalize("/works/OL1W", copy.deepcopy(doc)) == doc


def test_a_key_that_isnt_a_string_is_left_alone():
    doc = {"key": "/books/OL1M", "type": {"key": "/type/edition"}, "identifiers": {"key": ["x"]}}
    assert normalize("/books/OL1M", copy.deepcopy(doc)) == doc
