"""py.test tests for addbook"""

import datetime as dt
import io
from unittest.mock import Mock

import pytest
import requests
import web

from infogami.utils import delegate
from openlibrary import accounts
from openlibrary.core.models import User
from openlibrary.mocks.mock_infobase import MockSite
from openlibrary.utils.request_context import site

from .. import addbook, models


@pytest.fixture(autouse=True)
def initialized_site(monkeypatch):
    current = MockSite()
    monkeypatch.setattr(web.ctx, "site", current, raising=False)
    token = site.set(current)
    models.setup()
    yield
    site.reset(token)


def strip_nones(d):
    return {k: v for k, v in d.items() if v is not None}


def mock_user():
    return type(
        "MockUser",
        (object,),
        {
            "is_admin": lambda slf: False,
            "is_super_librarian": lambda slf: False,
            "is_super_librarian_or_higher": lambda slf: slf.is_admin() or slf.is_super_librarian(),
            "is_librarian": lambda slf: False,
            "is_librarian_or_higher": lambda slf: False,
            "is_usergroup_member": lambda slf, grp: False,
            "can_edit_ocaid": User.can_edit_ocaid,
        },
    )()


def mock_super_librarian():
    """Moving an edition between works is restricted to this level and above."""
    user = mock_user()
    user.is_super_librarian = lambda: True
    user.is_librarian = lambda: True
    user.is_librarian_or_higher = lambda: True
    return user


class TestSaveBookHelper:
    def test_authors(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)

        s = addbook.SaveBookHelper(None, None)

        def f(data):
            return strip_nones(s.process_work(web.storage(data)))

        assert f({}) == {}
        assert f({"authors": []}) == {}
        assert f({"authors": [{"type": "/type/author_role"}]}) == {}

    @pytest.mark.parametrize(
        ("posted", "expected"),
        [
            (["", "/tags/OL1T", "/tags/OL2T"], [{"key": "/tags/OL1T"}, {"key": "/tags/OL2T"}]),
            (["", "/tags/OL1T", "/tags/OL1T"], [{"key": "/tags/OL1T"}]),
            ([""], None),
        ],
    )
    def test_genres(self, monkeypatch, posted, expected):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)
        monkeypatch.setattr(addbook, "get_tags_of_type", lambda fld: [web.storage(key="/tags/OL1T"), web.storage(key="/tags/OL2T")])
        work = addbook.SaveBookHelper(None, None).process_work(web.storage({"genres": posted}))
        assert "genres" in work
        assert work.genres == expected

    def test_genres_outside_the_vocabulary_are_refused_unless_already_saved(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)
        monkeypatch.setattr(addbook, "get_tags_of_type", lambda fld: [web.storage(key="/tags/OL1T")])
        saved = web.storage(key="/works/OL1W", genres=[{"key": "/tags/OL5T"}])
        helper = addbook.SaveBookHelper(saved, None)
        work = helper.process_work(web.storage({"genres": ["", "/tags/OL1T", "/tags/OL5T"]}))
        assert work.genres == [{"key": "/tags/OL1T"}, {"key": "/tags/OL5T"}]
        for stray in ("/tags/OL9T", "/people/foo"):
            with pytest.raises(addbook.ValidationException):
                helper.process_work(web.storage({"genres": ["", stray]}))

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            (b"work--title=A&work--genres=&work--genres=%2Ftags%2FOL1T&work--genres=%2Ftags%2FOL2T", ["", "/tags/OL1T", "/tags/OL2T"]),
            (b"work--title=A&work--genres=", [""]),
            (b"work--title=A", None),
        ],
    )
    def test_the_edit_form_keeps_every_posted_genre(self, monkeypatch, body, expected):
        env = {
            "REQUEST_METHOD": "POST",
            "CONTENT_TYPE": "application/x-www-form-urlencoded",
            "CONTENT_LENGTH": str(len(body)),
            "wsgi.input": io.BytesIO(body),
        }
        monkeypatch.setattr(web.ctx, "env", env, raising=False)
        # web.py keeps the parsed body on ctx; each case is a new request.
        monkeypatch.delattr(web.ctx, "data", raising=False)
        i = addbook.edit_form_input()
        assert i["work--title"] == "A"
        assert i.get("work--genres") == expected

    @pytest.mark.parametrize("url", ["javascript:alert(1)", "JavaScript:alert(1)", " javascript:alert(1)", "data:text/html,x", "//example.com/"])
    def test_links_must_be_http_urls(self, monkeypatch, url):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)
        links = [web.storage(title="Site", url=url)]
        helper = addbook.SaveBookHelper(None, None)
        with pytest.raises(addbook.ValidationException):
            helper.process_work(web.storage({"links": links}))
        with pytest.raises(addbook.ValidationException):
            helper.process_edition(web.storage({"links": links}))

    def test_http_links_are_kept(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)
        links = [web.storage(title="Site", url="https://example.com/"), web.storage(title="Old", url="http://example.org/")]
        helper = addbook.SaveBookHelper(None, None)
        assert helper.process_work(web.storage({"links": links})).links == links
        assert helper.process_edition(web.storage({"links": links})).links == links

    def test_genres_not_posted_are_left_alone(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)
        assert "genres" not in addbook.SaveBookHelper(None, None).process_work(web.storage({"title": "A"}))

    @pytest.mark.parametrize(("saved_ocaid", "copied"), [(None, True), ("homesteaders0000jose", False)])
    def test_adding_an_ocaid_copies_the_scan_cover(self, monkeypatch, saved_ocaid, copied):
        admin = mock_user()
        admin.is_admin = lambda: True
        monkeypatch.setattr(accounts, "get_current_user", lambda: admin)
        calls = []
        monkeypatch.setattr(addbook, "copy_scan_cover", lambda edition, **kwargs: calls.append(edition.key))
        site.get().save_many(
            [
                {"type": {"key": "/type/work"}, "key": "/works/OL1W", "title": "Homesteaders"},
                {"type": {"key": "/type/edition"}, "key": "/books/OL1M", "title": "Homesteaders", "works": [{"key": "/works/OL1W"}]}
                | ({"ocaid": saved_ocaid} if saved_ocaid else {}),
            ]
        )
        formdata = web.storage(
            {
                "work--key": "/works/OL1W",
                "work--title": "Homesteaders",
                "edition--title": "Homesteaders",
                "edition--works--0--key": "/works/OL1W",
                "edition--ocaid": "homesteaders0000jose",
            }
        )
        addbook.SaveBookHelper(site.get().get("/works/OL1W"), site.get().get("/books/OL1M")).save(formdata)
        assert site.get().get("/books/OL1M").ocaid == "homesteaders0000jose"
        assert calls == (["/books/OL1M"] if copied else [])

    def test_editing_orphan_creates_work(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)

        site.get().save_many(
            [
                {
                    "type": {"key": "/type/edition"},
                    "key": "/books/OL1M",
                    "title": "Original Edition Title",
                }
            ]
        )
        edition = site.get().get("/books/OL1M")

        formdata = web.storage(
            {
                "work--key": "",
                "work--title": "Original Edition Title",
                "edition--title": "Original Edition Title",
            }
        )

        s = addbook.SaveBookHelper(None, edition)
        s.save(formdata)

        assert len(site.get().docs) == 2
        assert site.get().get("/works/OL1W") is not None
        assert site.get().get("/works/OL1W").title == "Original Edition Title"

    def test_never_create_an_orphan(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)

        site.get().save_many(
            [
                {
                    "type": {"key": "/type/work"},
                    "key": "/works/OL1W",
                    "title": "Original Work Title",
                },
                {
                    "type": {"key": "/type/edition"},
                    "key": "/books/OL1M",
                    "title": "Original Edition Title",
                    "works": [{"key": "/works/OL1W"}],
                },
            ]
        )
        edition = site.get().get("/books/OL1M")
        work = site.get().get("/works/OL1W")

        formdata = web.storage(
            {
                "work--key": "/works/OL1W",
                "work--title": "Original Work Title",
                "edition--title": "Original Edition Title",
                "edition--works--0--key": "",
            }
        )

        s = addbook.SaveBookHelper(work, edition)
        s.save(formdata)
        print(site.get().get("/books/OL1M").title)
        assert site.get().get("/books/OL1M").works[0].key == "/works/OL1W"

    def test_moving_orphan(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)

        site.get().save_many(
            [
                {
                    "type": {"key": "/type/edition"},
                    "key": "/books/OL1M",
                    "title": "Original Edition Title",
                }
            ]
        )
        edition = site.get().get("/books/OL1M")

        formdata = web.storage(
            {
                "work--key": "",
                "work--title": "Original Edition Title",
                "edition--title": "Original Edition Title",
                "edition--works--0--key": "/works/OL1W",
            }
        )

        s = addbook.SaveBookHelper(None, edition)
        s.save(formdata)

        assert len(site.get().docs) == 1
        assert site.get().get("/books/OL1M").works[0].key == "/works/OL1W"

    def test_moving_orphan_ignores_work_edits(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)

        site.get().save_many(
            [
                {
                    "type": {"key": "/type/work"},
                    "key": "/works/OL1W",
                    "title": "Original Work Title",
                },
                {
                    "type": {"key": "/type/edition"},
                    "key": "/books/OL1M",
                    "title": "Original Edition Title",
                },
            ]
        )
        edition = site.get().get("/books/OL1M")

        formdata = web.storage(
            {
                "work--key": "",
                "work--title": "Modified Work Title",
                "edition--title": "Original Edition Title",
                "edition--works--0--key": "/works/OL1W",
            }
        )

        s = addbook.SaveBookHelper(None, edition)
        s.save(formdata)

        assert site.get().get("/works/OL1W").title == "Original Work Title"

    def test_editing_work(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)

        site.get().save_many(
            [
                {
                    "type": {"key": "/type/work"},
                    "key": "/works/OL1W",
                    "title": "Original Work Title",
                },
                {
                    "type": {"key": "/type/edition"},
                    "key": "/books/OL1M",
                    "title": "Original Edition Title",
                    "works": [{"key": "/works/OL1W"}],
                },
            ]
        )

        work = site.get().get("/works/OL1W")
        edition = site.get().get("/books/OL1M")

        formdata = web.storage(
            {
                "work--key": "/works/OL1W",
                "work--title": "Modified Work Title",
                "edition--title": "Original Edition Title",
                "edition--works--0--key": "/works/OL1W",
            }
        )

        s = addbook.SaveBookHelper(work, edition)
        s.save(formdata)

        assert site.get().get("/works/OL1W").title == "Modified Work Title"
        assert site.get().get("/books/OL1M").title == "Original Edition Title"

    def test_editing_edition(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)

        site.get().save_many(
            [
                {
                    "type": {"key": "/type/work"},
                    "key": "/works/OL1W",
                    "title": "Original Work Title",
                },
                {
                    "type": {"key": "/type/edition"},
                    "key": "/books/OL1M",
                    "title": "Original Edition Title",
                    "works": [{"key": "/works/OL1W"}],
                },
            ]
        )

        work = site.get().get("/works/OL1W")
        edition = site.get().get("/books/OL1M")

        formdata = web.storage(
            {
                "work--key": "/works/OL1W",
                "work--title": "Original Work Title",
                "edition--title": "Modified Edition Title",
                "edition--works--0--key": "/works/OL1W",
            }
        )

        s = addbook.SaveBookHelper(work, edition)
        s.save(formdata)

        assert site.get().get("/works/OL1W").title == "Original Work Title"
        assert site.get().get("/books/OL1M").title == "Modified Edition Title"

    def test_process_edition_treats_empty_weight_and_dimensions_as_cleared(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)

        s = addbook.SaveBookHelper(None, None)
        edition = s.process_edition(web.storage({"weight": None, "physical_dimensions": None}))

        assert edition.weight is None
        assert edition.physical_dimensions is None

    def test_clearing_weight_and_dimensions_without_units(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)

        site.get().save_many(
            [
                {
                    "type": {"key": "/type/work"},
                    "key": "/works/OL1W",
                    "title": "Original Work Title",
                },
                {
                    "type": {"key": "/type/edition"},
                    "key": "/books/OL1M",
                    "title": "Original Edition Title",
                    "works": [{"key": "/works/OL1W"}],
                    "weight": "0.000",
                    "physical_dimensions": "9 x 6 x 1 inches",
                },
            ]
        )

        work = site.get().get("/works/OL1W")
        edition = site.get().get("/books/OL1M")
        formdata = web.storage(
            {
                "work--key": "/works/OL1W",
                "work--title": "Original Work Title",
                "edition--title": "Modified Edition Title",
                "edition--works--0--key": "/works/OL1W",
                "edition--weight--value": "",
                "edition--physical_dimensions--units": "inches",
                "edition--physical_dimensions--height": "",
                "edition--physical_dimensions--width": "",
                "edition--physical_dimensions--depth": "",
            }
        )

        s = addbook.SaveBookHelper(work, edition)
        s.save(formdata)

        saved_edition = site.get().get("/books/OL1M")
        assert saved_edition.title == "Modified Edition Title"
        assert saved_edition.weight is None
        assert saved_edition.physical_dimensions is None

    def test_unparseable_weight_and_dimensions_survive_unrelated_edit(self, monkeypatch):
        """Values the form can't display render as empty inputs; saving must not wipe them."""
        monkeypatch.setattr(accounts, "get_current_user", mock_user)

        site.get().save_many(
            [
                {
                    "type": {"key": "/type/work"},
                    "key": "/works/OL1W",
                    "title": "Original Work Title",
                },
                {
                    "type": {"key": "/type/edition"},
                    "key": "/books/OL1M",
                    "title": "Original Edition Title",
                    "works": [{"key": "/works/OL1W"}],
                    "weight": "about 2 lbs",
                    "physical_dimensions": "24 cm",
                },
            ]
        )

        work = site.get().get("/works/OL1W")
        edition = site.get().get("/books/OL1M")
        # What the browser posts: empty inputs, plus the default "centimeters" radio
        # the template checks when it can't parse the stored dimensions.
        formdata = web.storage(
            {
                "work--key": "/works/OL1W",
                "work--title": "Original Work Title",
                "edition--title": "Modified Edition Title",
                "edition--works--0--key": "/works/OL1W",
                "edition--weight--value": "",
                "edition--physical_dimensions--units": "centimeters",
                "edition--physical_dimensions--height": "",
                "edition--physical_dimensions--width": "",
                "edition--physical_dimensions--depth": "",
            }
        )

        s = addbook.SaveBookHelper(work, edition)
        s.save(formdata)

        saved_edition = site.get().get("/books/OL1M")
        assert saved_edition.title == "Modified Edition Title"
        assert saved_edition.weight == "about 2 lbs"
        assert saved_edition.physical_dimensions == "24 cm"

    def test_clearing_weight_with_unit_checked_and_replacing_unparseable_dimensions(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)

        site.get().save_many(
            [
                {
                    "type": {"key": "/type/work"},
                    "key": "/works/OL1W",
                    "title": "Original Work Title",
                },
                {
                    "type": {"key": "/type/edition"},
                    "key": "/books/OL1M",
                    "title": "Original Edition Title",
                    "works": [{"key": "/works/OL1W"}],
                    "weight": "300 grams",
                    "physical_dimensions": "24 cm",
                },
            ]
        )

        work = site.get().get("/works/OL1W")
        edition = site.get().get("/books/OL1M")
        # The browser still posts the checked unit radio for an emptied weight.
        formdata = web.storage(
            {
                "work--key": "/works/OL1W",
                "work--title": "Original Work Title",
                "edition--title": "Original Edition Title",
                "edition--works--0--key": "/works/OL1W",
                "edition--weight--value": "",
                "edition--weight--units": "grams",
                "edition--physical_dimensions--units": "centimeters",
                "edition--physical_dimensions--height": "24",
                "edition--physical_dimensions--width": "16",
                "edition--physical_dimensions--depth": "2",
            }
        )

        s = addbook.SaveBookHelper(work, edition)
        s.save(formdata)

        saved_edition = site.get().get("/books/OL1M")
        assert saved_edition.weight is None
        assert saved_edition.physical_dimensions == "24 x 16 x 2 centimeters"

    def test_editing_work_and_edition(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)

        site.get().save_many(
            [
                {
                    "type": {"key": "/type/work"},
                    "key": "/works/OL1W",
                    "title": "Original Work Title",
                },
                {
                    "type": {"key": "/type/edition"},
                    "key": "/books/OL1M",
                    "title": "Original Edition Title",
                    "works": [{"key": "/works/OL1W"}],
                },
            ]
        )

        work = site.get().get("/works/OL1W")
        edition = site.get().get("/books/OL1M")

        formdata = web.storage(
            {
                "work--key": "/works/OL1W",
                "work--title": "Modified Work Title",
                "edition--title": "Modified Edition Title",
                "edition--works--0--key": "/works/OL1W",
            }
        )

        s = addbook.SaveBookHelper(work, edition)
        s.save(formdata)

        assert site.get().get("/works/OL1W").title == "Modified Work Title"
        assert site.get().get("/books/OL1M").title == "Modified Edition Title"

    def test_moving_edition(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_super_librarian)

        site.get().save_many(
            [
                {
                    "type": {"key": "/type/work"},
                    "key": "/works/OL1W",
                    "title": "Original Work Title",
                },
                {
                    "type": {"key": "/type/edition"},
                    "key": "/books/OL1M",
                    "title": "Original Edition Title",
                    "works": [{"key": "/works/OL1W"}],
                },
            ]
        )

        work = site.get().get("/works/OL1W")
        edition = site.get().get("/books/OL1M")

        formdata = web.storage(
            {
                "work--key": "/works/OL1W",
                "work--title": "Original Work Title",
                "edition--title": "Original Edition Title",
                "edition--works--0--key": "/works/OL2W",
            }
        )

        s = addbook.SaveBookHelper(work, edition)
        s.save(formdata)

        assert site.get().get("/books/OL1M").works[0].key == "/works/OL2W"

    def test_moving_edition_ignores_changes_to_work(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_super_librarian)

        site.get().save_many(
            [
                {
                    "type": {"key": "/type/work"},
                    "key": "/works/OL1W",
                    "title": "Original Work Title",
                },
                {
                    "type": {"key": "/type/edition"},
                    "key": "/books/OL1M",
                    "title": "Original Edition Title",
                    "works": [{"key": "/works/OL1W"}],
                },
            ]
        )

        work = site.get().get("/works/OL1W")
        edition = site.get().get("/books/OL1M")

        formdata = web.storage(
            {
                "work--key": "/works/OL1W",
                "work--title": "Modified Work Title",
                "edition--title": "Original Edition Title",
                "edition--works--0--key": "/works/OL2W",  # Changing work
            }
        )

        s = addbook.SaveBookHelper(work, edition)
        s.save(formdata)

        assert site.get().get("/works/OL1W").title == "Original Work Title"

    def test_moving_edition_to_new_work(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_super_librarian)

        site.get().save_many(
            [
                {
                    "type": {"key": "/type/work"},
                    "key": "/works/OL100W",
                    "title": "Original Work Title",
                    "authors": [{"key": "/authors/OL123A"}],
                    "subjects": [{"key": "/subjects/Horror"}],
                },
                {
                    "type": {"key": "/type/edition"},
                    "key": "/books/OL1M",
                    "title": "Original Edition Title",
                    "works": [{"key": "/works/OL100W"}],
                },
            ]
        )

        work = site.get().get("/works/OL100W")
        edition = site.get().get("/books/OL1M")

        formdata = web.storage(
            {
                "work--key": "/works/OL100W",
                "work--title": "FOO BAR",
                "edition--title": "Original Edition Title",
                "edition--works--0--key": "__new__",
            }
        )

        s = addbook.SaveBookHelper(work, edition)
        s.save(formdata)

        assert len(site.get().docs) == 3
        # Should create new work with edition data
        assert site.get().get("/works/OL1W") is not None
        new_work = site.get().get("/books/OL1M").works[0]
        assert new_work.key == "/works/OL1W"
        assert new_work.title == "Original Edition Title"
        # Should ignore edits to work data
        assert site.get().get("/works/OL100W").title == "Original Work Title"
        # Should ignore authors/subjects by default
        assert not new_work.authors
        assert not new_work.subjects

    def test_moving_edition_to_new_work_can_copy_data(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_super_librarian)

        site.get().save_many(
            [
                {
                    "type": {"key": "/type/work"},
                    "key": "/works/OL100W",
                    "title": "Original Work Title",
                    "authors": [{"key": "/authors/OL123A"}],
                    "subjects": [{"key": "/subjects/Horror"}],
                },
                {
                    "type": {"key": "/type/edition"},
                    "key": "/books/OL1M",
                    "title": "Original Edition Title",
                    "works": [{"key": "/works/OL100W"}],
                },
            ]
        )

        work = site.get().get("/works/OL100W")
        edition = site.get().get("/books/OL1M")

        formdata = web.storage(
            {
                "work--key": "/works/OL100W",
                "work--title": "FOO BAR",
                "edition--title": "Original Edition Title",
                "edition--works--0--key": "__new__",
                "new_work_options--copy_authors": "yes",
                "new_work_options--copy_subjects": "yes",
            }
        )
        # But if we pass in the authors/subjects, it should use them
        s = addbook.SaveBookHelper(work, edition)
        s.save(formdata)

        assert len(site.get().docs) == 3
        old_work = site.get().get("/works/OL100W")
        new_work = site.get().get("/books/OL1M").works[0]
        assert new_work.key != old_work.key
        # Should ignore authors/subjects by default
        assert new_work.authors == old_work.authors
        assert new_work.subjects == old_work.subjects

    def test_moving_edition_to_new_work_copy_when_none(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_super_librarian)

        site.get().save_many(
            [
                {
                    "type": {"key": "/type/work"},
                    "key": "/works/OL100W",
                    "title": "Original Work Title",
                },
                {
                    "type": {"key": "/type/edition"},
                    "key": "/books/OL1M",
                    "title": "Original Edition Title",
                    "works": [{"key": "/works/OL100W"}],
                },
            ]
        )

        work = site.get().get("/works/OL100W")
        edition = site.get().get("/books/OL1M")

        formdata = web.storage(
            {
                "work--key": "/works/OL100W",
                "work--title": "FOO BAR",
                "edition--title": "Original Edition Title",
                "edition--works--0--key": "__new__",
                "new_work_options--copy_authors": "yes",
                "new_work_options--copy_subjects": "yes",
            }
        )
        # But if we pass in the authors/subjects, it should use them
        s = addbook.SaveBookHelper(work, edition)
        s.save(formdata)

        assert len(site.get().docs) == 3
        old_work = site.get().get("/works/OL100W")
        new_work = site.get().get("/books/OL1M").works[0]
        assert new_work.key != old_work.key
        # Should ignore authors/subjects by default
        assert not new_work.authors
        assert not new_work.subjects

    @pytest.mark.parametrize(
        ("current_ocaid", "submitted_ocaid"),
        [
            (None, "newitem00arch"),
            ("olditem00arch", "newitem00arch"),
            ("olditem00arch", None),
        ],
    )
    def test_ocaid_changes_need_admin(self, monkeypatch, current_ocaid, submitted_ocaid):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)
        s = addbook.SaveBookHelper(None, self._edition_with_ocaid(current_ocaid))

        with pytest.raises(addbook.ValidationException):
            s._prevent_ocaid_deletion(self._ocaid_form(submitted_ocaid))

    @pytest.mark.parametrize("current_ocaid", [None, "olditem00arch"])
    def test_top_level_ocaid_field_needs_admin(self, monkeypatch, current_ocaid):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)
        s = addbook.SaveBookHelper(None, self._edition_with_ocaid(current_ocaid))
        form = self._ocaid_form(current_ocaid)
        form.ocaid = "newitem00arch"

        with pytest.raises(addbook.ValidationException):
            s._prevent_ocaid_deletion(form)

    @pytest.mark.parametrize("ocaid", [None, "olditem00arch"])
    def test_unchanged_ocaid_is_allowed(self, monkeypatch, ocaid):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)
        s = addbook.SaveBookHelper(None, self._edition_with_ocaid(ocaid))

        s._prevent_ocaid_deletion(self._ocaid_form(ocaid))

    @pytest.mark.parametrize(("is_admin", "is_super_librarian", "allowed"), [(True, False, True), (False, True, False)])
    def test_only_admins_can_add_ocaid(self, monkeypatch, is_admin, is_super_librarian, allowed):
        def user():
            u = mock_user()
            u.is_admin = lambda: is_admin
            u.is_super_librarian = lambda: is_super_librarian
            return u

        monkeypatch.setattr(accounts, "get_current_user", user)
        s = addbook.SaveBookHelper(None, self._edition_with_ocaid(None))

        if allowed:
            s._prevent_ocaid_deletion(self._ocaid_form("newitem00arch"))
        else:
            with pytest.raises(addbook.ValidationException):
                s._prevent_ocaid_deletion(self._ocaid_form("newitem00arch"))

    @staticmethod
    def _edition_with_ocaid(ocaid):
        doc = {"type": {"key": "/type/edition"}, "key": "/books/OL1M", "title": "Edition"}
        if ocaid:
            doc["ocaid"] = ocaid
        site.get().save(doc)
        return site.get().get("/books/OL1M")

    @staticmethod
    def _ocaid_form(ocaid):
        identifiers = [{"name": "ocaid", "value": ocaid}] if ocaid else []
        return web.storage(identifiers=identifiers)

    def _work_and_edition(self):
        """Seed high work OLIDs on purpose.

        A freshly created work takes the next key MockSite has free, which is
        /works/OL1W -- so seeding low numbers lets a wrongly created work land
        on top of a seeded one and read as "nothing happened".
        """
        site.get().save_many(
            [
                {"type": {"key": "/type/work"}, "key": "/works/OL100W", "title": "Original Work Title"},
                {"type": {"key": "/type/work"}, "key": "/works/OL200W", "title": "Another Work"},
                {
                    "type": {"key": "/type/edition"},
                    "key": "/books/OL1M",
                    "title": "Original Edition Title",
                    "works": [{"key": "/works/OL100W"}],
                },
            ]
        )
        return site.get().get("/works/OL100W"), site.get().get("/books/OL1M")

    def test_unprivileged_user_cannot_move_an_edition(self, monkeypatch):
        """The form hides the field, so a POST naming another work is hand-crafted."""
        monkeypatch.setattr(accounts, "get_current_user", mock_user)
        work, edition = self._work_and_edition()

        formdata = web.storage(
            {
                "work--key": "/works/OL100W",
                "work--title": "Original Work Title",
                "edition--title": "Original Edition Title",
                "edition--works--0--key": "/works/OL200W",
            }
        )
        addbook.SaveBookHelper(work, edition).save(formdata)

        assert site.get().get("/books/OL1M").works[0].key == "/works/OL100W"

    def test_unprivileged_user_cannot_move_an_edition_to_a_new_work(self, monkeypatch):
        monkeypatch.setattr(accounts, "get_current_user", mock_user)
        work, edition = self._work_and_edition()
        doc_count = len(site.get().docs)

        formdata = web.storage(
            {
                "work--key": "/works/OL100W",
                "work--title": "Original Work Title",
                "edition--title": "Original Edition Title",
                "edition--works--0--key": "__new__",
            }
        )
        addbook.SaveBookHelper(work, edition).save(formdata)

        assert site.get().get("/books/OL1M").works[0].key == "/works/OL100W"
        assert len(site.get().docs) == doc_count

    def test_unprivileged_user_can_still_edit_the_rest_of_the_edition(self, monkeypatch):
        """Only the work field is pinned; the edit itself must still go through."""
        monkeypatch.setattr(accounts, "get_current_user", mock_user)
        work, edition = self._work_and_edition()

        formdata = web.storage(
            {
                "work--key": "/works/OL100W",
                "work--title": "Original Work Title",
                "edition--title": "Corrected Edition Title",
                "edition--works--0--key": "/works/OL200W",
            }
        )
        addbook.SaveBookHelper(work, edition).save(formdata)

        saved = site.get().get("/books/OL1M")
        assert saved.title == "Corrected Edition Title"
        assert saved.works[0].key == "/works/OL100W"

    def test_unprivileged_user_can_still_give_an_orphan_a_work(self, monkeypatch):
        """An orphan has no work to be moved away from, so it is out of scope.

        Asserted as an equality on purpose: `.works` is infogami's Nothing when
        unset, and Nothing indexes and attribute-accesses without raising, so a
        `!=` here would pass even if the edition were left orphaned.
        """
        monkeypatch.setattr(accounts, "get_current_user", mock_user)
        site.get().save_many([{"type": {"key": "/type/edition"}, "key": "/books/OL1M", "title": "Orphan Edition"}])
        edition = site.get().get("/books/OL1M")

        formdata = web.storage(
            {
                "work--key": "",
                "work--title": "Orphan Edition",
                "edition--title": "Orphan Edition",
                "edition--works--0--key": "/works/OL1W",
            }
        )
        addbook.SaveBookHelper(None, edition).save(formdata)

        assert site.get().get("/books/OL1M").works[0].key == "/works/OL1W"


class TestAddBookOcaid:
    @pytest.fixture
    def post(self, monkeypatch):
        """POST /books/add with an ocaid; returns render_template's args, or None if it got past the ocaid check."""

        def _post(user_factory):
            monkeypatch.setattr(accounts, "get_current_user", user_factory)
            monkeypatch.setattr(web, "input", lambda **kw: web.storage(kw, book_title="Book", id_name="ocaid", id_value="newitem00arch"))
            monkeypatch.setattr(addbook.spamcheck, "is_spam", lambda *a, **kw: False)
            monkeypatch.setattr(addbook, "get_recaptcha", lambda: None)
            monkeypatch.setattr(addbook, "render_template", lambda *a, **kw: a)

            class PastOcaidCheck(Exception):
                pass

            def past_check(*a, **kw):
                raise PastOcaidCheck

            monkeypatch.setattr(addbook.utils, "unflatten", past_check)
            try:
                # `addbook.addbook` is shadowed by a later class of the same name, so look the page up by path.
                return delegate.pages["/books/add"][None]().POST()
            except PastOcaidCheck:
                return None

        return _post

    def test_non_admin_cannot_add_ocaid(self, post):
        assert post(mock_user)[0] == "message.html"

    def test_admin_can_add_ocaid(self, post):
        def admin():
            u = mock_user()
            u.is_admin = lambda: True
            return u

        assert post(admin) is None


class TestAddBookRecaptcha:
    @pytest.fixture
    def post(self, monkeypatch):
        """POST /books/add as a logged-in user; returns render_template's (args, kwargs), or None if nothing was rendered."""

        def _post(recap, matches=None, user=None, **form):
            monkeypatch.setattr(accounts, "get_current_user", lambda: user or mock_user())
            monkeypatch.setattr(web, "input", lambda **kw: web.storage(kw, book_title="Book", authors=[], author_names=[], **form))
            monkeypatch.setitem(web.ctx, "ip", "127.0.0.1")
            monkeypatch.setattr(addbook.spamcheck, "is_spam", lambda *a, **kw: False)
            monkeypatch.setattr(addbook, "get_recaptcha", lambda: recap)
            monkeypatch.setattr(addbook, "render_template", lambda *a, **kw: (a, kw))
            monkeypatch.setattr(addbook.utils, "unflatten", lambda i: i)
            monkeypatch.setattr(addbook, "DocSaveHelper", lambda: Mock(create_authors_from_form_data=Mock(return_value=None)))
            page = delegate.pages["/books/add"][None]()
            monkeypatch.setattr(page, "find_matches", lambda i: matches)
            monkeypatch.setattr(page, "no_match", lambda *a: None)
            return page.POST()

        return _post

    @staticmethod
    def recaptcha(solved: bool):
        return Mock(public_key="key", validate_response=Mock(return_value=solved))

    def test_logged_in_user_must_solve_captcha(self, post):
        (template, title, _), _ = post(self.recaptcha(solved=False))
        assert template == "message.html"
        assert title == "Recaptcha solution was incorrect"

    def test_solved_captcha_gets_through(self, post):
        assert post(self.recaptcha(solved=True)) is None

    def test_exempt_user_skips_captcha(self, post):
        assert post(None) is None

    def test_match_page_gets_its_own_captcha(self, post):
        recap = self.recaptcha(solved=True)
        (template, *_), kw = post(recap, matches=[web.storage(key="/works/OL1W")])
        assert template == "books/check"
        assert kw["recaptcha"] is recap

    def test_bad_input_is_rejected_before_spending_the_token(self, post, monkeypatch):
        monkeypatch.setattr(addbook, "is_valid_web_book_url", lambda url: False)
        recap = self.recaptcha(solved=True)
        (template, title, _), _ = post(recap)
        assert (template, title) == ("message.html", "Invalid Book URL")
        recap.validate_response.assert_not_called()

    def test_captcha_fails_closed(self, post):
        recap = self.recaptcha(solved=True)
        post(recap)
        assert recap.validate_response.call_args.kwargs["fail_open"] is False

    def test_non_librarian_cannot_post_a_book_url(self, post):
        recap = self.recaptcha(solved=True)
        (template, title, _), _ = post(recap, web_book_url="https://coupons.example")
        assert (template, title) == ("message.html", "Permission denied")
        recap.validate_response.assert_not_called()

    def test_librarian_can_post_a_book_url(self, post):
        librarian = mock_user()
        librarian.is_librarian_or_higher = lambda: True
        assert post(None, user=librarian, web_book_url="https://example.org/book") is None


class TestValidateResponse:
    @pytest.fixture
    def validate(self, monkeypatch):
        """Recaptcha.validate_response against a canned reply from Google; `reply` may be an exception."""
        from openlibrary.plugins.recaptcha import recaptcha

        def _validate(reply, fail_open):
            def fake_get(*a, **kw):
                if isinstance(reply, Exception):
                    raise reply
                return reply

            monkeypatch.setattr(recaptcha.requests, "get", fake_get)
            return recaptcha.Recaptcha("pk", "sk").validate_response("token", "127.0.0.1", fail_open=fail_open)

        return _validate

    @staticmethod
    def reply(json=None, status=200):
        r = Mock(status_code=status)
        r.raise_for_status = Mock(side_effect=None if status < 400 else requests.exceptions.HTTPError())
        r.json = Mock(return_value=json) if json is not None else Mock(side_effect=ValueError("not json"))
        return r

    @pytest.mark.parametrize("fail_open", [True, False])
    @pytest.mark.parametrize(
        "reply",
        [requests.exceptions.Timeout(), "html", "5xx"],
        ids=["timeout", "non-json", "server-error"],
    )
    def test_unreachable_google_follows_fail_open(self, validate, reply, fail_open):
        reply = {"html": self.reply(), "5xx": self.reply(json={}, status=502)}.get(reply, reply)
        assert validate(reply, fail_open) is fail_open

    def test_unknown_error_code_refused_when_failing_closed(self, validate):
        reply = self.reply(json={"success": False, "error-codes": ["something-new"]})
        assert validate(reply, fail_open=True) is True
        assert validate(reply, fail_open=False) is False

    def test_solved_token_passes_either_way(self, validate):
        assert validate(self.reply(json={"success": True}), fail_open=False) is True


class TestGetRecaptcha:
    @pytest.fixture
    def recaptcha_for(self, monkeypatch):
        """get_recaptcha() for a user whose account is `age_days` old; None means exempt."""
        monkeypatch.setattr(addbook.config, "plugin_recaptcha", web.storage(public_key="pk", private_key="sk"), raising=False)

        def _for(age_days=0, tags=(), librarian=False, admin=False, logged_in=True):
            created = dt.datetime.now(dt.UTC).replace(tzinfo=None) - dt.timedelta(days=age_days)
            account = Mock(creation_time=Mock(return_value=created), has_tag=lambda tag: tag in tags)
            user = mock_user()
            user.get_account = lambda: account
            user.is_librarian = lambda: librarian
            user.is_admin = lambda: admin
            monkeypatch.setattr(accounts, "get_current_user", lambda: user if logged_in else None)
            return addbook.get_recaptcha()

        return _for

    def test_new_account_gets_a_captcha(self, recaptcha_for):
        assert recaptcha_for(age_days=5) is not None

    def test_thirty_day_old_account_still_gets_one(self, recaptcha_for):
        assert recaptcha_for(age_days=30) is not None

    def test_older_account_is_exempt(self, recaptcha_for):
        assert recaptcha_for(age_days=60) is None

    def test_logged_out_gets_a_captcha(self, recaptcha_for):
        assert recaptcha_for(logged_in=False) is not None

    @pytest.mark.parametrize("kw", [{"tags": ("trusted-user",)}, {"librarian": True}, {"admin": True}])
    def test_trusted_new_accounts_are_exempt(self, recaptcha_for, kw):
        assert recaptcha_for(age_days=1, **kw) is None


class TestDaisyPage:
    def test_redirects_to_archive_item_for_edition_with_ocaid(self, monkeypatch):
        site.get().save(
            {
                "type": {"key": "/type/edition"},
                "key": "/books/OL1M",
                "title": "Accessible Book",
                "ocaid": "testitem00archive",
            }
        )

        redirects = []

        def seeother(url):
            redirects.append(url)
            raise RuntimeError("redirect")

        monkeypatch.setattr(addbook.web, "seeother", seeother)

        with pytest.raises(RuntimeError, match="redirect"):
            addbook.daisy().GET("/books/OL1M")
        assert redirects == ["https://archive.org/details/testitem00archive"]

    def test_redirect_escapes_archive_item_identifier(self, monkeypatch):
        site.get().save(
            {
                "type": {"key": "/type/edition"},
                "key": "/books/OL1M",
                "title": "Accessible Book",
                "ocaid": "test item/archive",
            }
        )

        redirects = []

        def seeother(url):
            redirects.append(url)
            raise RuntimeError("redirect")

        monkeypatch.setattr(addbook.web, "seeother", seeother)

        with pytest.raises(RuntimeError, match="redirect"):
            addbook.daisy().GET("/books/OL1M")
        assert redirects == ["https://archive.org/details/test%20item%2Farchive"]


@pytest.mark.usefixtures("mock_site")
class TestMakeWork:
    def test_make_author_adds_the_correct_key(self):
        author_key = "OL123A"
        author_name = "Samuel Clemens"
        author = site.get().new(
            "/authors/OL123A",
            {"key": author_key, "type": {"key": "/type/author"}, "name": author_name},
        )
        assert addbook.make_author(author_key, author_name) == author

    def test_make_work_does_indeed_make_a_work(self):
        doc = {
            "author_key": ["OL123A"],
            "author_name": ["Samuel Clemens"],
            "key": "/works/OL123W",
            "type": "work",
            "language": ["eng"],
            "title": "The Celebrated Jumping Frog of Calaveras County",
        }

        author_key = "OL123A"
        author_name = "Samuel Clemens"
        author = site.get().new(
            "/authors/OL123A",
            {"key": author_key, "type": {"key": "/type/author"}, "name": author_name},
        )

        web_doc = web.Storage(
            {
                "author_key": ["OL123A"],
                "author_name": ["Samuel Clemens"],
                "key": "/works/OL123W",
                "type": "work",
                "language": ["eng"],
                "title": "The Celebrated Jumping Frog of Calaveras County",
                "authors": [author],
                "cover_url": "/static/images/icons/avatar_book-sm.png",
                "ia": [],
                "first_publish_year": None,
            }
        )

        assert addbook.make_work(doc) == web_doc

    def test_make_work_handles_no_author(self):
        doc = {
            "key": "/works/OL123W",
            "type": "work",
            "language": ["eng"],
            "title": "The Celebrated Jumping Frog of Calaveras County",
        }

        web_doc = web.Storage(
            {
                "key": "/works/OL123W",
                "type": "work",
                "language": ["eng"],
                "title": "The Celebrated Jumping Frog of Calaveras County",
                "authors": [],
                "cover_url": "/static/images/icons/avatar_book-sm.png",
                "ia": [],
                "first_publish_year": None,
            }
        )

        assert addbook.make_work(doc) == web_doc


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("", True),
        ("https://example.com/book", True),
        ("http://example.com", True),
        ("javascript:alert(1)", False),
        ("ftp://example.com/book", False),
        ("not a url", False),
        ("https://", False),
        ("//example.com/book", False),
    ],
)
def test_is_valid_web_book_url(url, expected):
    assert addbook.is_valid_web_book_url(url) is expected


class TestEditSavedFlash:
    """``add_edit_saved_flash``: the thank-you every save gets, and the Tasks pitch at most once a day."""

    @pytest.fixture
    def saved(self, monkeypatch):
        seen = web.storage(flash=[], cookies={}, set_cookies={})
        monkeypatch.setattr(addbook, "add_flash_message", lambda type, message: seen.flash.append((type, message)))
        monkeypatch.setattr(web, "cookies", lambda: seen.cookies)
        monkeypatch.setattr(web, "setcookie", lambda name, value, expires="": seen.set_cookies.update({name: expires}))
        monkeypatch.setattr(addbook.pitch, "encode", lambda book_keys=(): "most-read-2026-11:485")
        return seen

    def test_pitches_tasks_and_marks_it_seen_for_a_day(self, saved):
        addbook.add_edit_saved_flash("/books/OL1M")
        assert saved.flash == [("edit-saved", "most-read-2026-11:485")]
        assert saved.set_cookies == {addbook.pitch.SEEN_COOKIE: 24 * 60 * 60}

    # The dismiss cookie names the running projects, which it reads from the store: worked out in the test, not at import.
    @pytest.mark.parametrize("cookie", [lambda: addbook.pitch.SEEN_COOKIE, addbook.pitch.dismiss_cookie])
    def test_only_thanks_once_seen_today_or_closed(self, saved, cookie):
        saved.cookies[cookie()] = "1"
        addbook.add_edit_saved_flash("/books/OL1M")
        assert saved.flash == [("edit-saved", "")]
        assert saved.set_cookies == {}

    def test_nothing_to_pitch_leaves_tomorrows_chance_alone(self, saved, monkeypatch):
        monkeypatch.setattr(addbook.pitch, "encode", lambda book_keys=(): "")
        addbook.add_edit_saved_flash()
        assert saved.flash == [("edit-saved", "")]
        assert saved.set_cookies == {}

    def test_a_broken_cache_still_thanks_the_editor(self, saved, monkeypatch):
        def broken(book_keys=()):
            raise RuntimeError("memcache is down")

        monkeypatch.setattr(addbook.pitch, "encode", broken)
        addbook.add_edit_saved_flash("/books/OL1M")
        assert saved.flash == [("edit-saved", "")]


class TestSiteContextMigration:
    @pytest.fixture(params=["missing", "different"])
    def current(self, mock_site, monkeypatch, request):
        # Normal mock_site sets both handles; separate them to catch legacy reads.
        if request.param == "missing":
            monkeypatch.delitem(web.ctx, "site")
        else:
            monkeypatch.setitem(web.ctx, "site", MockSite())
        monkeypatch.setattr(mock_site, "can_write", Mock(return_value=True), raising=False)
        monkeypatch.setattr(mock_site, "seq", Mock(next_value=Mock(return_value=17)), raising=False)
        for key, value in {"home": "http://openlibrary.org", "path": "/books/add", "fullpath": "/books/add", "lang": "en"}.items():
            monkeypatch.setitem(web.ctx, key, value)
        monkeypatch.setattr(addbook, "get_recaptcha", lambda: None)
        monkeypatch.setattr(accounts, "get_current_user", lambda: Mock(can_edit_ocaid=lambda: True))
        monkeypatch.setattr(addbook.spamcheck, "is_spam", lambda *args, **kwargs: False)
        monkeypatch.setattr(addbook, "add_edit_saved_flash", lambda *keys: None)
        monkeypatch.setattr(addbook.utils, "get_message", lambda key: "Saved book")
        return mock_site

    @pytest.mark.parametrize(
        ("type_", "key"),
        [("author", "/authors/OL1A"), ("work", "/works/OL1W"), ("edition", "/books/OL1M"), ("list", "/list/OL17L"), ("series", "/series/OL17L")],
    )
    def test_new_doc_uses_current_site(self, current, type_, key):
        doc = addbook.new_doc("/type/" + type_, title="New record")
        assert doc._site is current
        assert doc.key == key
        assert doc.title == "New record"
        if type_ in {"list", "series"}:
            current.seq.next_value.assert_called_once_with("list")

    def test_add_book_post_saves_author_work_and_edition(self, current, monkeypatch):
        form = {
            "book_title": "New book",
            "publisher": "Publisher",
            "publish_date": "2020",
            "authors--0--author--key": "__new__",
            "author_names--0": "New author",
        }
        monkeypatch.setattr(web, "input", lambda **defaults: web.storage(defaults, **form))
        with pytest.raises(web.HTTPError, match="303 See Other"):
            delegate.pages["/books/add"][None]().POST()
        assert current.get("/authors/OL1A").name == "New author"
        work = current.get("/works/OL1W")
        edition = current.get("/books/OL1M")
        assert work.title == edition.title == "New book"
        assert work.authors[0].author.key == "/authors/OL1A"
        assert edition.works[0].key == work.key
        assert current.changesets[-1]["kind"] == "add-book"
        assert current.changesets[-1]["comment"] == "Saved book"
        assert dict(web.ctx.headers)["Location"].endswith("/edit?mode=add-work")

    @pytest.fixture
    def post_add(self, current, monkeypatch):
        solr = Mock()
        solr.select.return_value = Mock(num_found=0, docs=[])
        monkeypatch.setattr(addbook, "get_solr", lambda: solr)

        def post(form):
            monkeypatch.setattr(web, "input", lambda **defaults: web.storage(defaults, **form))
            with pytest.raises(web.HTTPError, match="303 See Other"):
                delegate.pages["/books/add"][None]().POST()
            return solr

        return post

    @pytest.mark.parametrize(
        "author_fields",
        [
            {"authors--0--author--key": "", "author_names--0": ""},
            {"authors--0--author--key": "  ", "author_names--0": ""},
            {},
        ],
    )
    def test_add_book_without_an_author_saves_a_work_without_authors(self, current, post_add, author_fields):
        solr = post_add(
            {
                "book_title": "New book",
                "publisher": "Test Press",
                "publish_date": "2020",
                **author_fields,
            }
        )
        work = current.docs["/works/OL1W"]
        assert work["title"] == "New book"
        assert "authors" not in work
        assert len(solr.select.call_args_list) == 2
        assert solr.select.call_args_list[-1].args[0] == {"title": "New book", "author_key": ""}

    def test_add_book_keeps_a_picked_author(self, current, post_add):
        current.save_many([{"type": {"key": "/type/author"}, "key": "/authors/OL9A", "name": "Known author"}])
        post_add({"book_title": "New book", "authors--0--author--key": "/authors/OL9A", "author_names--0": "Known author"})
        work = current.docs["/works/OL1W"]
        assert [author["author"]["key"] for author in work["authors"]] == ["/authors/OL9A"]

    def test_add_book_drops_a_blank_row_between_authors(self, current, post_add):
        current.save_many([{"type": {"key": "/type/author"}, "key": "/authors/OL9A", "name": "Known author"}])
        post_add(
            {
                "book_title": "New book",
                "authors--0--author--key": "/authors/OL9A",
                "author_names--0": "Known author",
                "authors--1--author--key": "",
                "author_names--1": "",
                "authors--2--author--key": "__new__",
                "author_names--2": "New author",
            }
        )
        authors = current.docs["/works/OL1W"]["authors"]
        assert [author["author"]["key"] for author in authors] == ["/authors/OL9A", "/authors/OL1A"]
        assert current.get("/authors/OL9A").name == "Known author"
        assert current.get("/authors/OL1A").name == "New author"

    def test_add_book_reposted_from_the_check_page_without_authors(self, current, post_add):
        post_add({"book_title": "New book", "publisher": "Publisher", "work": "none-of-these"})
        assert "authors" not in current.docs["/works/OL1W"]

    def test_add_book_without_an_author_can_list_multiple_matches(self, current, monkeypatch):
        works = [Mock(), Mock()]
        solr = Mock()
        solr.select.return_value = Mock(num_found=2, docs=works)
        monkeypatch.setattr(addbook, "get_solr", lambda: solr)
        render = Mock(return_value="matches page")
        monkeypatch.setattr(addbook, "render_template", render)
        form = {"book_title": "New book", "publisher": "Publisher", "authors--0--author--key": "", "author_names--0": ""}
        monkeypatch.setattr(web, "input", lambda **defaults: web.storage(defaults, **form))
        assert delegate.pages["/books/add"][None]().POST() == "matches page"
        template, i, matches = render.call_args.args
        assert (template, i.authors, i.author_names, matches) == ("books/check", [], [], works)

    @pytest.mark.parametrize("matched_work", [False, True])
    def test_add_book_with_an_ocaid_copies_the_scan_cover(self, current, monkeypatch, matched_work):
        form = {
            "book_title": "New book",
            "publisher": "Publisher",
            "publish_date": "2020",
            "authors--0--author--key": "/authors/OL9A",
            "author_names--0": "Author",
            "id_name": "ocaid",
            "id_value": "newbook0000auth",
        }
        monkeypatch.setattr(web, "input", lambda **defaults: web.storage(defaults, **form))
        current.save_many(
            [
                {"type": {"key": "/type/author"}, "key": "/authors/OL9A", "name": "Author"},
                {"type": {"key": "/type/work"}, "key": "/works/OL5W", "title": "New book"},
            ]
        )
        monkeypatch.setattr(delegate.pages["/books/add"][None], "find_matches", lambda self, i: current.get("/works/OL5W") if matched_work else None)
        copied = []
        monkeypatch.setattr(addbook, "copy_scan_cover", lambda edition, **kwargs: copied.append((edition.key, edition.ocaid)))
        with pytest.raises(web.HTTPError, match="303 See Other"):
            delegate.pages["/books/add"][None]().POST()
        assert copied == [("/books/OL1M", "newbook0000auth")]

    @pytest.mark.parametrize(
        ("handler", "key", "type_"),
        [(addbook.book_edit, "/books/OL1M", "edition"), (addbook.work_edit, "/works/OL1W", "work"), (addbook.author_edit, "/authors/OL1A", "author")],
    )
    @pytest.mark.parametrize("allowed", [False, True])
    def test_edit_get_uses_current_permissions_and_records(self, current, monkeypatch, handler, key, type_, allowed):
        current.quicksave("/works/OL2W", "/type/work", title="Parent")
        current.quicksave(key, "/type/" + type_, title="Current record", works=[{"key": "/works/OL2W"}])
        current.can_write.return_value = allowed
        get = Mock(wraps=current.get)
        monkeypatch.setattr(current, "get", get)
        monkeypatch.setattr(web, "input", lambda **defaults: web.storage(v="1"))
        render = Mock()
        monkeypatch.setattr(addbook, "render_template", render)
        handler().GET(key)
        current.can_write.assert_called_once_with(key)
        if allowed:
            if handler is addbook.author_edit:
                get.assert_called_with(key)
            else:
                get.assert_called_with(key, 1)
            assert render.call_args.args[1]._site is current
        else:
            get.assert_not_called()
            assert web.ctx.status == "403 Forbidden"
            assert render.call_args.args[0] == "permission_denied"

    @pytest.mark.parametrize(
        ("handler", "key", "type_"),
        [(addbook.book_edit, "/books/OL1M", "edition"), (addbook.work_edit, "/works/OL1W", "work"), (addbook.author_edit, "/authors/OL1A", "author")],
    )
    def test_edit_post_saves_current_record(self, current, monkeypatch, handler, key, type_):
        current.quicksave(key, "/type/" + type_, title="Before", name="Before")
        fields = {"_comment": "Edit record", "_save": "Save", f"{type_}--key": key, f"{type_}--title": "After"}
        if type_ == "author":
            fields["author--name"] = "After"
        monkeypatch.setattr(web, "input", lambda **defaults: web.storage(dict(defaults) | fields))
        with pytest.raises(web.HTTPError, match="303 See Other"):
            handler().POST(key)
        assert current.get(key).title == "After"
        assert current.changesets[-1]["comment"] == "Edit record"
