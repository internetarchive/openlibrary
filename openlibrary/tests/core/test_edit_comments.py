import pytest

from openlibrary.contribute.field_guides import get_field_guides
from openlibrary.core import edit_comments
from openlibrary.core.edit_comments import FIELD_NAMES, edit_comment_label, filled_in_comment

WRITTEN_BY_OPEN_LIBRARY = [
    *edit_comments._fixed_comments(),
    "Filled in Page count from Open Library Tasks",
    "Filled in Literary form and Genres from Open Library Tasks",
    "Filled in Publisher from the book page",
    "Undid filling in ISBN",
    "reverted to revision 3",
    "Added an ISBN 10 identifier.",
    "Added an ISBN 13 identifier.",
    "undo Update covers",
]
WRITTEN_BY_PEOPLE = ["Counted the pages in my copy", "Filled in the gaps", "undo", "revert to revision", "/b/id/1-S.jpg"]


@pytest.fixture
def translated(monkeypatch):
    monkeypatch.setattr(edit_comments, "_", lambda text, **kwargs: f"[{text}]" % kwargs)


@pytest.mark.parametrize("comment", WRITTEN_BY_OPEN_LIBRARY)
def test_english_is_unchanged(comment, request_context_fixture):
    request_context_fixture(lang="en")
    assert edit_comment_label(comment) == comment


@pytest.mark.parametrize("comment", WRITTEN_BY_OPEN_LIBRARY)
def test_own_comments_are_translated(comment, translated):
    assert edit_comment_label(comment).startswith("[")


@pytest.mark.parametrize("comment", WRITTEN_BY_PEOPLE)
def test_peoples_comments_are_left_alone(comment, translated):
    assert edit_comment_label(comment) == comment


def test_field_names_are_translated(translated):
    assert edit_comment_label("Filled in Page count from Open Library Tasks") == "[Filled in [Page count] from Open Library Tasks]"


@pytest.mark.parametrize(
    ("comment", "label"),
    [
        ("undo Update covers", "[undo [Update covers]]"),
        ("undo undo Update covers", "[undo undo Update covers]"),
        ("undo " * 2000 + "Update covers", "[" + "undo " * 2000 + "Update covers]"),
    ],
    ids=["one", "two", "two thousand"],
)
def test_only_the_first_undo_is_translated(comment, label, translated):
    assert edit_comment_label(comment) == label


def test_no_comment():
    assert edit_comment_label(None) == ""


def test_field_names_match_the_field_guides(request_context_fixture):
    request_context_fixture(lang="en")
    # A cover's comment is the image's address.
    assert {f: guide.label for f, guide in get_field_guides().items() if f != "covers"} == FIELD_NAMES


@pytest.mark.parametrize(
    "comment",
    [
        *(filled_in_comment([f]) for f in FIELD_NAMES),
        *(filled_in_comment([f], from_book_page=True) for f in FIELD_NAMES),
        *(f"Undid filling in {FIELD_NAMES[f]}" for f in FIELD_NAMES),
        filled_in_comment(["literary_forms", "genres"]),
    ],
)
def test_saved_tasks_comments_are_translated_when_shown(comment, translated):
    assert edit_comment_label(comment).startswith("[")
