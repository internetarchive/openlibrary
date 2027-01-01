from types import SimpleNamespace

import pytest
import web

from openlibrary.core import tags


def test_a_tag_reference_reads_the_same_in_every_stored_shape():
    assert tags.tag_key("/tags/OL1T") == "/tags/OL1T"
    assert tags.tag_key({"key": "/tags/OL1T"}) == "/tags/OL1T"
    assert tags.tag_key(web.storage(key="/tags/OL1T")) == "/tags/OL1T"
    assert tags.tag_key(None) is None
    assert tags.tag_key("") is None


def test_work_tag_keys_flattens_one_or_many():
    work = {"literary_forms": [{"key": "/tags/OL1T"}], "subgenres": {"key": "/tags/OL4T"}, "genres": ["/tags/OL2T", {"key": "/tags/OL3T"}]}
    assert tags.work_tag_keys(work, "literary_forms") == ["/tags/OL1T"]
    assert tags.work_tag_keys(work, "genres") == ["/tags/OL2T", "/tags/OL3T"]
    assert tags.work_tag_keys(work, "subgenres") == ["/tags/OL4T"]
    assert tags.work_tag_keys(work, "audiences") == []


def test_work_tags_keeps_field_order_and_skips_unknown_tags(monkeypatch):
    found = {
        "/tags/OL1T": web.storage(key="/tags/OL1T", name="Fiction", tag_type="literary_form"),
        "/tags/OL2T": web.storage(key="/tags/OL2T", name="Crime", tag_type="genres"),
    }
    site = SimpleNamespace(get_many=lambda keys: [found[k] for k in keys if k in found])
    monkeypatch.setattr(tags, "site", SimpleNamespace(get=lambda: site))
    work = {"genres": ["/tags/OL2T", "/tags/OL9T"], "literary_forms": ["/tags/OL1T"]}
    assert [t["name"] for t in tags.work_tags(work)] == ["Fiction", "Crime"]
    assert tags.work_tags({}) == []


@pytest.fixture(autouse=True)
def fresh_tag_cache():
    tags.clear_cache()
    yield
    tags.clear_cache()


def fake_site(found: dict, by_type: dict):
    return SimpleNamespace(
        things=lambda q: by_type.get(q["tag_type"], []),
        get_many=lambda keys: [found[k] for k in keys if k in found],
    )


def test_a_field_s_tags_come_from_every_tag_type_it_has_been_called(monkeypatch):
    found = {
        "/tags/OL1T": web.storage(key="/tags/OL1T", name="Romance", tag_type="genres", tag_description="Love"),
        "/tags/OL2T": web.storage(key="/tags/OL2T", name="Crime", tag_type="genre"),
        "/tags/OL3T": web.storage(key="/tags/OL3T", name="", tag_type="genre"),
    }
    site = fake_site(found, {"genres": ["/tags/OL1T"], "genre": ["/tags/OL2T", "/tags/OL3T"]})
    monkeypatch.setattr(tags, "site", SimpleNamespace(get=lambda: site))
    assert [t.name for t in tags.get_tags_of_type("genres")] == ["Crime", "Romance"]
    assert tags.find_tag("genres", "/tags/OL1T").tag_description == "Love"
    assert tags.find_tag("genres", "/tags/OL3T") is None
    assert [o["value"] for o in tags.tag_options("genres")] == ["/tags/OL2T", "/tags/OL1T"]


def test_the_literary_form_is_read_by_name(monkeypatch):
    found = {
        "/tags/OL1T": web.storage(key="/tags/OL1T", name="Fiction", tag_type="literary_form"),
        "/tags/OL2T": web.storage(key="/tags/OL2T", name="Nonfiction", tag_type="literary_form"),
    }
    site = fake_site(found, {"literary_form": ["/tags/OL1T", "/tags/OL2T"]})
    monkeypatch.setattr(tags, "site", SimpleNamespace(get=lambda: site))
    assert tags.tag_key_named("literary_forms", "fiction") == "/tags/OL1T"
    assert tags.tag_key_named("literary_forms", "poetry") is None
    assert tags.literary_form_of({"literary_forms": [{"key": "/tags/OL2T"}]}) == "nonfiction"
    assert tags.is_nonfiction({"literary_forms": ["/tags/OL2T"]})
    assert not tags.is_nonfiction({"literary_forms": ["/tags/OL1T"]})
    assert not tags.is_nonfiction({})
    # A key the vocabulary no longer has reads as unset.
    assert tags.literary_form_of({"literary_forms": ["/tags/OL9T"]}) == ""
    assert tags.work_tag_names({"literary_forms": ["/tags/OL1T"]}, "literary_forms") == ["Fiction"]


def test_the_summary_names_form_then_genres_and_drops_a_nonfiction_work_s_genres(monkeypatch):
    found = {
        "/tags/OL1T": web.storage(key="/tags/OL1T", name="Fiction", tag_type="literary_form"),
        "/tags/OL2T": web.storage(key="/tags/OL2T", name="Nonfiction", tag_type="literary_form"),
        "/tags/OL3T": web.storage(key="/tags/OL3T", name="Historical", tag_type="genres"),
        "/tags/OL4T": web.storage(key="/tags/OL4T", name="Regency", tag_type="subgenres"),
    }
    site = fake_site(found, {"literary_form": ["/tags/OL1T", "/tags/OL2T"], "genres": ["/tags/OL3T"], "subgenres": ["/tags/OL4T"]})
    monkeypatch.setattr(tags, "site", SimpleNamespace(get=lambda: site))
    genres = {"genres": ["/tags/OL3T"], "subgenres": ["/tags/OL4T"]}
    assert tags.work_tag_summary({**genres, "literary_forms": ["/tags/OL1T"]}) == ["Fiction", "Historical", "Regency"]
    assert tags.work_tag_summary({**genres, "literary_forms": ["/tags/OL2T"]}) == ["Nonfiction"]
    assert tags.work_tag_summary(genres) == ["Historical", "Regency"]
    assert tags.work_tag_summary(None) == []


@pytest.mark.parametrize(
    ("singular", "plural"),
    [
        ("Glass", "Glasses"),
        ("Box", "Boxes"),
        ("Wolf", "Wolves"),
        ("Dish", "Dishes"),
        ("Church", "Churches"),
        ("Story", "Stories"),
        ("Thriller", "Thrillers"),
        ("Business", "Businesses"),
    ],
)
def test_a_plural_reaches_the_same_stem_as_its_singular(singular, plural):
    assert tags._words(plural) == tags._words(singular)


@pytest.mark.parametrize("word", ["Glass", "Bus", "Analysis", "Business", "Series", "Species"])
def test_a_word_that_only_looks_plural_is_left_alone(word):
    # A word already ending in s, or one whose "s" is part of the word, must not lose letters.
    assert tags._words(word) == [word.casefold()]


def test_the_subjects_name_a_plural_genre(monkeypatch):
    found = {"/tags/OL1T": web.storage(key="/tags/OL1T", name="Glass", tag_type="genre")}
    site = fake_site(found, {"genre": list(found)})
    monkeypatch.setattr(tags, "site", SimpleNamespace(get=lambda: site))
    assert tags.subject_matches("genres", ["Glasses"]) == {"/tags/OL1T": ["Glasses"]}
    # And a subject that only looks like a plural of a tag does not name it.
    found["/tags/OL2T"] = web.storage(key="/tags/OL2T", name="Note", tag_type="genre")
    site = fake_site(found, {"genre": list(found)})
    monkeypatch.setattr(tags, "site", SimpleNamespace(get=lambda: site))
    assert tags.subject_matches("genres", ["Not"]) == {}


def test_the_subjects_name_genres_by_slug_as_whole_words(monkeypatch):
    found = {
        "/tags/OL1T": web.storage(key="/tags/OL1T", name="Horror", tag_type="genre", slugs=["horror", "ghost_stories"]),
        "/tags/OL2T": web.storage(key="/tags/OL2T", name="Historical", tag_type="genre"),
        "/tags/OL3T": web.storage(key="/tags/OL3T", name="Science Fiction", tag_type="genre"),
        "/tags/OL4T": web.storage(key="/tags/OL4T", name="Thriller", tag_type="genre"),
    }
    site = fake_site(found, {"genre": list(found)})
    monkeypatch.setattr(tags, "site", SimpleNamespace(get=lambda: site))
    # A tag without slugs matches on its name.
    assert tags.find_tag("genres", "/tags/OL2T").slugs == ["historical"]
    subjects = ["Horror stories", "Fiction, science fiction, apocalyptic", "History", "Thrillers", "Ghost stories", "Children's fiction"]
    assert tags.subject_matches("genres", subjects) == {
        "/tags/OL1T": ["Horror stories", "Ghost stories"],
        "/tags/OL3T": ["Fiction, science fiction, apocalyptic"],
        "/tags/OL4T": ["Thrillers"],
    }
    assert tags.subject_matches("genres", []) == {}


def test_a_picker_marks_the_work_s_genres_and_suggests_from_its_subjects(monkeypatch):
    found = {
        "/tags/OL1T": web.storage(key="/tags/OL1T", name="Horror", tag_type="genre"),
        "/tags/OL2T": web.storage(key="/tags/OL2T", name="Romance", tag_type="genre"),
    }
    site = fake_site(found, {"genre": list(found)})
    monkeypatch.setattr(tags, "site", SimpleNamespace(get=lambda: site))
    work = {"genres": [{"key": "/tags/OL2T"}], "subjects": ["Horror stories"]}
    picker = tags.tag_picker(work, "genres")
    assert [o.label for o in picker["options"]] == ["Horror", "Romance"]
    assert picker["selected"] == ["/tags/OL2T"]
    assert picker["suggested"]["/tags/OL1T"]["subjects"] == ["Horror stories"]
    # A re-rendered form keeps what was posted, not what was saved.
    assert tags.tag_picker(work, "genres", selected=[])["selected"] == []


def test_a_picked_key_the_vocabulary_lacks_still_gets_a_chip(monkeypatch):
    found = {
        "/tags/OL1T": web.storage(key="/tags/OL1T", name="Horror", tag_type="genre"),
        "/tags/OL5T": web.storage(key="/tags/OL5T", name="Cozy", tag_type="subgenre"),
    }
    site = fake_site(found, {"genre": ["/tags/OL1T"]})
    monkeypatch.setattr(tags, "site", SimpleNamespace(get=lambda: site))
    picker = tags.tag_picker({"genres": ["/tags/OL5T", "/tags/OL9T", "/tags/OL1T"]}, "genres")
    assert [(o.value, o.label) for o in picker["options"]] == [("/tags/OL1T", "Horror"), ("/tags/OL5T", "Cozy"), ("/tags/OL9T", "/tags/OL9T")]


def test_the_tag_list_is_read_once_per_window(monkeypatch):
    reads = []
    site = SimpleNamespace(things=lambda q: reads.append(q) or [], get_many=lambda keys: [])
    monkeypatch.setattr(tags, "site", SimpleNamespace(get=lambda: site))
    tags.get_tags_of_type("genres")
    tags.get_tags_of_type("genres")
    assert len(reads) == 2  # one per tag type the field has had, then cached
