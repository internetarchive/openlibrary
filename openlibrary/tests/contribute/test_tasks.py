import pytest

from openlibrary.contribute import initiatives, supply, tasks
from openlibrary.contribute.tasks import Task
from openlibrary.plugins.openlibrary import contribute

NONFICTION = "/tags/OL9T"


class FakeEdition(dict):
    key = "/books/OL1M"


class FakeWork(dict):
    key = "/works/OL1W"


class FakeAuthor(dict):
    key = "/authors/OL1A"


@pytest.fixture(autouse=True)
def nonfiction_by_key(monkeypatch):
    """Spare the tests a site: a work is nonfiction when its literary form is the NONFICTION key."""
    monkeypatch.setattr(tasks, "is_nonfiction", lambda work: work.get("literary_forms") == [NONFICTION])


def test_tasks_are_the_empty_fields_most_valuable_first():
    ed = FakeEdition(covers=[1], publishers=[], languages=None, lccn=["75425165"], number_of_pages=320, isbn_13=["9780140449266"], publish_date="2003")
    assert [t.field for t in tasks.tasks_for(ed)] == ["oclc_numbers", "languages", "publishers"]
    ed["covers"] = []
    assert tasks.tasks_for(ed)[0].field == "covers"


def test_an_author_s_only_task_is_a_photo_and_a_book_never_has_one():
    assert [t.key for t in tasks.tasks_for(FakeAuthor(name="An Author"))] == ["OL1A/photos"]
    # A removed photo leaves -1 behind.
    assert tasks.is_missing(FakeAuthor(photos=[-1]), "photos")
    assert tasks.tasks_for(FakeAuthor(photos=[-1, 5543033])) == []
    assert "photos" not in [t.field for t in tasks.tasks_for(FakeEdition())]


def test_an_author_has_no_work_whatever_their_record_answers_for_works():
    assert tasks.work_of(FakeAuthor(works=object())) is None


def test_a_task_s_id_names_an_author_or_an_edition():
    assert (tasks.key_of("OL1A"), tasks.key_of("OL1M")) == ("/authors/OL1A", "/books/OL1M")


def test_a_project_is_about_authors_only_when_every_detail_is_an_author_s():
    assert tasks.about_authors(("photos",))
    assert not tasks.about_authors(("photos", "covers"))
    assert not tasks.about_authors(())


def test_the_literary_form_is_a_task_on_the_edition_when_its_work_has_none():
    work = FakeWork()
    ed = FakeEdition(works=[work])
    assert tasks.is_missing(ed, "literary_forms")
    assert tasks.is_missing(ed, "literary_forms", work=FakeWork(literary_forms=[{"key": "/tags/OL1T"}])) is False
    # A bare key, as the tags migration stored genres, counts as filled too.
    work["literary_forms"] = "/tags/OL1T"
    assert not tasks.is_missing(ed, "literary_forms")
    # An orphan edition has no work to put the answer on.
    assert not tasks.is_missing(FakeEdition(), "literary_forms")


def test_genres_are_a_task_until_the_work_has_some_or_is_nonfiction():
    ed = FakeEdition(works=[FakeWork()])
    assert tasks.is_missing(ed, "genres")
    assert tasks.is_missing(ed, "genres", work=FakeWork(literary_forms=["/tags/OL1T"]))
    assert not tasks.is_missing(ed, "genres", work=FakeWork(genres=["/tags/OL2T"]))
    # The genre vocabulary is for fiction: a nonfiction work has nothing to fill in.
    assert not tasks.is_missing(ed, "genres", work=FakeWork(literary_forms=[NONFICTION]))
    assert not tasks.is_missing(FakeEdition(), "genres")


def test_the_genres_follow_the_literary_form_as_its_companion():
    assert tasks.COMPANIONS == {"literary_forms": "genres"}
    assert {"literary_forms", "genres"} == tasks.WORK_FIELDS


def test_a_cover_is_missing_with_only_deleted_covers_but_not_on_a_scanned_book():
    assert tasks.is_missing(FakeEdition(covers=[-1]), "covers")
    assert not tasks.is_missing(FakeEdition(covers=[-1, 8478242]), "covers")
    assert not tasks.is_missing(FakeEdition(ocaid="goody"), "covers")


@pytest.mark.parametrize("fmt", ["Audio CD", "audiobook", "MP3 CD", "Audio Cassette", "CD", "Compact Disc"])
def test_a_recording_has_no_page_count_task(fmt):
    assert not tasks.is_missing(FakeEdition(physical_format=fmt), "number_of_pages")
    # Only the page count: a recording still has a publisher to fill in.
    assert tasks.is_missing(FakeEdition(physical_format=fmt), "publishers")


@pytest.mark.parametrize("fmt", ["", "Paperback", "Hardcover", "ebook", "CD-ROM"])
def test_print_and_ebook_editions_keep_the_page_count_task(fmt):
    assert tasks.is_missing(FakeEdition(physical_format=fmt), "number_of_pages")


def test_an_isbn_is_missing_until_either_form_is_there_but_not_before_isbns_existed():
    assert tasks.is_missing(FakeEdition(publish_date="1998"), "isbn")
    # No date: it could be from any year, so it stays a task.
    assert tasks.is_missing(FakeEdition(), "isbn")
    assert not tasks.is_missing(FakeEdition(isbn_10=["0140449264"]), "isbn")
    assert not tasks.is_missing(FakeEdition(isbn_13=["9780140449266"]), "isbn")
    assert not tasks.is_missing(FakeEdition(publish_date="March 1962"), "isbn")
    assert tasks.is_missing(FakeEdition(publish_date="Reprint of 1920 ed., 1998"), "isbn")


def test_an_isbn_s_values_are_both_forms():
    assert tasks.field_values(FakeEdition(isbn_13=["9780140449266"], isbn_10=["0140449264"]), "isbn") == ["9780140449266", "0140449264"]
    assert tasks.field_values(FakeEdition(), "isbn") == []


def test_a_publish_date_is_missing_when_blank():
    assert tasks.is_missing(FakeEdition(publish_date=""), "publish_date")
    assert not tasks.is_missing(FakeEdition(publish_date="2005"), "publish_date")


def test_impact_is_readers_times_points():
    assert tasks.impact(100, Task("OL1M", "publishers")) == 200
    assert tasks.impact(None, Task("OL1M", "languages")) == 15
    assert tasks.impact(5, Task("OL1M", "subtitle")) == 0


def test_candidates_are_none_while_the_gaps_build(monkeypatch):
    monkeypatch.setattr(supply.initiatives, "get_gaps", lambda initiative: None)
    assert supply.candidates(initiatives.MOST_READ, ("languages",)) is None


def test_candidates_are_the_initiative_s_editions_with_an_open_gap_in_the_fields(monkeypatch):
    gaps = [
        ["/books/OL1M", 10, ["languages"], []],
        ["/books/OL2M", 20, ["publishers"], ["lccn"]],
        ["/books/OL3M", 30, [], ["languages"]],
    ]
    asked = []
    monkeypatch.setattr(supply.initiatives, "get_gaps", lambda initiative: asked.append(initiative) or gaps)
    loaded = []
    monkeypatch.setattr(supply, "_load", lambda picks, batch: loaded.extend(picks) or iter(()))
    list(supply.candidates(initiatives.TAGS, ("languages", "publishers")))
    assert asked == [initiatives.TAGS]
    assert sorted(loaded) == [["/books/OL1M", 10, []], ["/books/OL2M", 20, ["lccn"]]]


def test_a_task_says_whether_the_answer_is_for_one_edition_or_every_edition(request_context_fixture):
    request_context_fixture(lang="en")
    assert "Penguin · 2008" in contribute.build_scope("number_of_pages", "Penguin · 2008")
    assert "this edition only" in contribute.build_scope("covers", "")
    assert "every edition" in contribute.build_scope("genres", "Penguin · 2008")
    assert "Penguin" not in contribute.build_scope("genres", "Penguin · 2008")
