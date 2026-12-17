"""A tag check: open while the work carries the tag and nobody has confirmed it; "no" takes the tag and its subjects off."""

from types import SimpleNamespace

import pytest
import web

from openlibrary.contribute import initiatives, save, tag_checks, tasks
from openlibrary.contribute.tag_checks import DICTIONARY
from openlibrary.plugins.openlibrary import contribute
from openlibrary.utils.request_context import RequestContextVars, req_context
from openlibrary.utils.request_context import site as site_context

CHECK = tag_checks.CHECKS[DICTIONARY]
TAG = "/tags/OL128T"
NOVEL = "/tags/OL135T"


class FakeStore(dict):
    def values(self, type=None, limit=100):
        return [doc for doc in dict.values(self) if doc.get("type") == type][:limit]


class FakeMemcache(dict):
    def set(self, key, value, expires=0):
        self[key] = value

    def delete(self, key):
        self.pop(key, None)


class FakeThing(dict):
    def __init__(self, key, type_key, **fields):
        super().__init__(**fields)
        self.key = key
        self.type = web.storage(key=type_key)

    def dict(self):
        return {"key": self.key} | self


def work(key="/works/OL1W", **fields):
    return FakeThing(key, "/type/work", **fields)


def edition(key, of):
    return FakeThing(key, "/type/edition", works=[of])


@pytest.fixture(autouse=True)
def site(monkeypatch):
    """A site with a store and a ``save`` that records its calls, the Dictionary tag in the vocabulary, and a shared cache."""
    saves = []
    fake = SimpleNamespace(store=FakeStore(), save=lambda doc, **kw: saves.append({"doc": doc} | kw), saves=saves)
    token = site_context.set(fake)
    monkeypatch.setattr(tag_checks, "tag_key_named", lambda fld, name: TAG if (fld, name) == ("content_formats", "Dictionary") else None)
    mc = FakeMemcache()
    monkeypatch.setattr(tag_checks.cache, "shared_cache", lambda: mc)
    yield fake
    site_context.reset(token)


@pytest.fixture
def in_english():
    """A request language, which a plural needs to pick its form."""
    token = req_context.set(RequestContextVars(x_forwarded_for=None, user_agent=None, lang="en", solr_editions=False, print_disabled=False))
    yield
    req_context.reset(token)


@pytest.mark.parametrize(
    "subject",
    [
        "Dictionaries",
        "dictionary",
        "Dictionary.",
        "English language -- Dictionaries",
        "Law dictionaries",
        "Dictionaries, Juvenile",
        "Picture dictionaries",
        "English language dictionaries french",
        "Dictionnaires",
        "Diccionarios",
        "Wörterbuch",
    ],
)
def test_a_subject_naming_the_form_goes_with_the_tag(subject):
    assert tag_checks.related_subjects({"subjects": [subject]}, CHECK) == [subject]


@pytest.mark.parametrize(
    "subject",
    [
        # A title, not a form: the book is about that dictionary.
        "Oxford English Dictionary",
        # The heading for an encyclopedia, and books about dictionaries.
        "Encyclopedias and dictionaries",
        "Children's encyclopedias and dictionaries",
        "Dictionaries as topic",
        "Dictionaries -- History and criticism",
        "English language -- Lexicography",
        "English language",
        "Vocabulary",
        "High interest-low vocabulary books",
    ],
)
def test_a_subject_that_is_still_true_of_another_kind_of_book_stays(subject):
    assert tag_checks.related_subjects({"subjects": [subject]}, CHECK) == []


def test_removing_the_tag_keeps_the_other_formats_and_subjects_in_order():
    doc = {"content_formats": [{"key": NOVEL}, {"key": TAG}], "subjects": ["Fiction", "Dictionaries", "Sisters", "English language dictionaries"]}
    assert tag_checks.without_tag(doc, CHECK) == ["Dictionaries", "English language dictionaries"]
    assert doc == {"content_formats": [{"key": NOVEL}], "subjects": ["Fiction", "Sisters"]}


def test_removing_the_only_format_drops_the_field_and_reads_a_bare_key():
    doc = {"content_formats": [TAG], "subjects": ["Fiction"]}
    assert tag_checks.without_tag(doc, CHECK) == []
    assert doc == {"subjects": ["Fiction"]}


def test_the_check_is_a_task_while_the_work_has_the_tag_and_nobody_confirmed_it():
    tagged = work(content_formats=[{"key": TAG}])
    ed = edition("/books/OL1M", tagged)
    assert tasks.is_missing(ed, DICTIONARY)
    assert [t.field for t in tasks.tasks_for_edition(ed) if t.field == DICTIONARY] == [DICTIONARY]
    # Another content format, or none, is nothing to check; neither is an edition with no work.
    assert not tasks.is_missing(edition("/books/OL2M", work(content_formats=[{"key": NOVEL}])), DICTIONARY)
    assert not tasks.is_missing(edition("/books/OL3M", work()), DICTIONARY)
    assert not tasks.is_missing(FakeThing("/books/OL4M", "/type/edition"), DICTIONARY)


def test_a_yes_closes_the_task_without_touching_the_record_and_the_next_read_sees_it(site):
    tagged = work(content_formats=[{"key": TAG}])
    ed = edition("/books/OL1M", tagged)
    # Read once, so the answer has a cached list to clear.
    assert tasks.is_missing(ed, DICTIONARY)
    tag_checks.confirm(tagged.key, DICTIONARY, "/people/mek")
    assert not tasks.is_missing(ed, DICTIONARY)
    assert site.saves == []
    doc = site.store["contribute-confirmed-OL1W-dictionary"]
    assert (doc["work"], doc["field"], doc["people"]) == ("/works/OL1W", DICTIONARY, ["/people/mek"])
    # The same person again adds nothing; a second person is noted.
    tag_checks.confirm(tagged.key, DICTIONARY, "/people/mek")
    tag_checks.confirm(tagged.key, DICTIONARY, "/people/drini")
    assert site.store["contribute-confirmed-OL1W-dictionary"]["people"] == ["/people/mek", "/people/drini"]


def test_a_no_saves_one_edit_that_names_what_it_removed(site, in_english):
    tagged = work(title="Little Women", content_formats=[{"key": TAG}], subjects=["Dictionaries", "Sisters"])
    save.save_tag_removal(tagged, DICTIONARY, initiative="dictionaries-2026-12")
    [call] = site.saves
    assert call["doc"] == {"key": "/works/OL1W", "title": "Little Women", "subjects": ["Sisters"]}
    assert call["comment"] == "Removed the Dictionary tag and the subject “Dictionaries” from Open Library Tasks"
    assert call["action"] == "edit-book"
    assert call["data"] == {"source": "contribute", "field": DICTIONARY, "initiative": "dictionaries-2026-12", "removed_subjects": ["Dictionaries"]}
    # The work object itself is untouched until the save lands.
    assert tagged["subjects"] == ["Dictionaries", "Sisters"]


def test_a_no_with_no_subjects_to_remove_and_a_note_of_the_librarian_s_own(site):
    save.save_tag_removal(work(content_formats=[{"key": TAG}]), DICTIONARY)
    save.save_tag_removal(work(content_formats=[{"key": TAG}]), DICTIONARY, note="It's a novel")
    assert [call["comment"] for call in site.saves] == ["Removed the Dictionary tag from Open Library Tasks", "It's a novel"]
    assert site.saves[0]["data"] == {"source": "contribute", "field": DICTIONARY, "removed_subjects": []}


@pytest.mark.parametrize(
    ("ddc", "label"),
    [
        ("813.4", "Literature"),
        # In the 800s a .3 is a period, not a dictionary.
        ("813.3", "Literature"),
        ("423", "Language dictionaries"),
        ("443.21", "Language dictionaries"),
        ("031", "General encyclopedias"),
        ("340.03", "Social sciences: dictionaries and encyclopedias"),
        ("610.3", "Technology and medicine: dictionaries and encyclopedias"),
        ("610.73", "Technology and medicine"),
        ("398.2103", "Social sciences: dictionaries and encyclopedias"),
        ("503", "Science: dictionaries and encyclopedias"),
        # Periods of history, not dictionaries.
        ("973.3", "History and geography"),
        ("940.3", "History and geography"),
        ("641.3", "Technology and medicine"),
        ("", ""),
        ("FIC", ""),
    ],
)
def test_a_dewey_number_reads_as_the_shelf_it_names(ddc, label):
    assert tag_checks.shelf_label(ddc) == label


def test_the_list_is_the_most_read_tagged_works_still_open(monkeypatch):
    asked = []
    novel, real, confirmed, untagged = (
        work("/works/OL1W", content_formats=[{"key": TAG}]),
        work("/works/OL2W", content_formats=[{"key": TAG}]),
        work("/works/OL3W", content_formats=[{"key": TAG}]),
        # Search still lists it, but the record has lost the tag since.
        work("/works/OL4W"),
    )
    things = {t.key: t for t in (novel, real, confirmed, untagged)}
    things |= {f"/books/OL{n}M": edition(f"/books/OL{n}M", w) for n, w in enumerate((novel, real, confirmed, untagged), start=1)}
    fake = SimpleNamespace(store=FakeStore(), get_many=lambda keys: [things[k] for k in keys if k in things])
    token = site_context.set(fake)
    monkeypatch.setattr(initiatives, "most_read_editions", lambda works, size: asked.append((works, size)) or [[f"/books/OL{n}M", 50 - n] for n in (1, 2, 3, 4)])
    tag_checks.confirm(confirmed.key, DICTIONARY, "/people/mek")
    try:
        assert initiatives.pick_tagged_dictionaries(2, fake) == [["/books/OL1M", 49], ["/books/OL2M", 48]]
        assert initiatives.pick_tagged_dictionaries(10, fake) == [["/books/OL1M", 49], ["/books/OL2M", 48]]
    finally:
        site_context.reset(token)
    assert asked[0] == ("type:work AND content_format_key:OL128T", 2)


def test_a_site_without_the_tag_has_no_list(monkeypatch):
    monkeypatch.setattr(tag_checks, "tag_key_named", lambda fld, name: None)
    assert initiatives.pick_tagged_dictionaries(10, None) == []


def test_the_project_is_a_draft_that_asks_the_one_question():
    project = initiatives.DICTIONARIES
    assert (project.size, project.fields, project.status()) == (1000, (DICTIONARY,), "draft")
    assert initiatives.NOT_FOUND_PEOPLE[DICTIONARY] == 3


def test_the_rows_are_yes_no_and_not_sure(monkeypatch):
    monkeypatch.setattr(contribute, "get_field_guides", lambda: {DICTIONARY: SimpleNamespace(not_found="Not sure")})
    rows = contribute.build_check_choices(DICTIONARY)
    assert [row.value for row in rows] == ["yes", "no", "unsure"]
    assert rows[2].label == "Not sure"


def test_a_receipt_says_what_was_decided():
    assert contribute.describe_verdict("yes") == "Confirmed as a dictionary"
    assert contribute.describe_verdict("no") == "Dictionary tag removed"
    assert contribute.describe_verdict("unsure") == ""
