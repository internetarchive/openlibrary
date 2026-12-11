"""The cover manager's list of images and the edit a save makes."""

import io
from unittest.mock import MagicMock

import pytest
import requests
import web
from PIL import Image as PILImage

from infogami.infobase.client import ClientException
from openlibrary.core.models import Image
from openlibrary.plugins.upstream import covers

SCAN = "https://archive.org/download/foo00bar/page"


class FakeEdition:
    def __init__(self, cover_ids, ocaid="foo00bar", isbn10=None):
        self.key = "/books/OL1M"
        self.type = web.storage(key="/type/edition")
        self.covers = cover_ids
        self.ocaid = ocaid
        self.isbn10 = isbn10
        self._site = MagicMock()
        self._site.get_many.return_value = []
        self._site.get.return_value = self
        self.saves = []
        self.title = "Fermat's Last Theorem"
        self.publishers = ["Pan"]
        self.physical_format = "Paperback"
        self.languages = [web.storage(key="/languages/eng", name="English")]

    def get_title(self):
        return self.title

    def get_authors(self):
        return [web.storage(key="/authors/OL1A", name="Simon Singh")]

    def get_publish_year(self):
        return 1997

    def get_covers(self):
        return [Image(self._site, "b", i) for i in self.covers or []]

    # `covers=None` stands for a record that has never had the field.
    def get(self, key, default=None):
        return getattr(self, key, default)

    def get_isbn10(self):
        return self.isbn10

    def _save(self, comment=None, action=None, data=None):
        self.saves.append((comment, action, data))


class FakeWork(FakeEdition):
    def __init__(self, cover_ids, edition_covers=()):
        super().__init__(cover_ids, ocaid=None)
        self.key = "/works/OL1W"
        self.type = web.storage(key="/type/work")
        self.edition_covers = edition_covers

    def get_covers(self, use_solr=True):
        return [Image(self._site, "w", i) for i in self.covers]

    def get_edition_covers(self):
        return [(web.storage(publishers=["Penguin"], publish_date="1990"), Image(self._site, "b", i)) for i in self.edition_covers]


def info(source_url="", olid="OL1M", author="/people/ada"):
    return web.storage(source_url=source_url, olid=olid, author=author, created=MagicMock(isoformat=lambda: "2024-03-02T00:00:00"), width=600, height=900)


@pytest.fixture
def infos(monkeypatch):
    """Coverstore metadata by cover id; ids left out look missing."""
    table = {}
    monkeypatch.setattr(Image, "info", lambda self, fetch_author=True, **kwargs: table.get(self.id))
    return table


@pytest.fixture
def uploads(monkeypatch):
    calls = []

    def fake_upload(category, olid, **kwargs):
        calls.append(kwargs)
        return web.storage(id=500)

    monkeypatch.setattr(covers, "upload_to_coverstore", fake_upload)
    return calls


class TestCoverManagerState:
    def test_scans_come_first_and_stay_listed(self, infos):
        infos[10] = info()
        state = covers.cover_manager_state(FakeEdition([10]))
        assert [item["id"] for item in state["items"]] == ["suggestion:archive-cover", "suggestion:archive-title", "img:10"]
        assert state["current"] == "img:10"

    def test_a_copied_scan_shows_as_its_copy(self, infos):
        infos[10] = info()
        infos[20] = info(source_url=f"{SCAN}/cover")
        state = covers.cover_manager_state(FakeEdition([10, 20]))
        assert [(item["id"], item["kind"]) for item in state["items"]] == [
            ("img:20", "archive_cover"),
            ("suggestion:archive-title", "archive_title"),
            ("img:10", "upload"),
        ]

    def test_an_edition_without_covers_suggests_its_scan(self, infos):
        state = covers.cover_manager_state(FakeEdition([]))
        assert state["current"] is None
        assert state["suggested"] == "suggestion:archive-cover"

    def test_an_edition_with_a_cover_suggests_nothing(self, infos):
        infos[10] = info()
        state = covers.cover_manager_state(FakeEdition([10]))
        assert (state["current"], state["suggested"]) == ("img:10", None)

    def test_no_scan_no_cover(self, infos):
        state = covers.cover_manager_state(FakeEdition([], ocaid=None))
        assert {k: state[k] for k in ("current", "suggested", "items")} == {"current": None, "suggested": None, "items": []}

    def test_an_edition_says_which_edition_it_is(self, infos):
        assert covers.cover_manager_state(FakeEdition([], ocaid=None))["edition"] == {
            "title": "Fermat's Last Theorem",
            "authors": ["Simon Singh"],
            "publishers": ["Pan"],
            "year": "1997",
            "format": "Paperback",
            "languages": ["English"],
        }

    def test_a_work_offers_its_editions_covers(self, infos):
        items = covers.cover_manager_state(FakeWork([], edition_covers=[70]))["items"]
        assert items == [
            {"id": "suggestion:edition-70", "kind": "edition", "suggestion": "edition-70", "thumb": items[0]["thumb"], "details": ["Penguin", "1990"]}
        ]
        assert "/b/id/70-M.jpg" in items[0]["thumb"]

    def test_a_work_names_no_edition(self, infos):
        assert "edition" not in covers.cover_manager_state(FakeWork([]))

    def test_a_work_offers_only_a_few_edition_covers(self, infos):
        items = covers.cover_manager_state(FakeWork([], edition_covers=range(70, 90)))["items"]
        assert len(items) == covers.MAX_EDITION_SUGGESTIONS

    def test_an_isbn_10_offers_amazons_cover_first(self, infos):
        items = covers.cover_manager_state(FakeEdition([], isbn10="0140449132"))["items"]
        assert [i["id"] for i in items] == ["suggestion:amazon", "suggestion:archive-cover", "suggestion:archive-title"]
        assert items[0]["thumb"] == "https://m.media-amazon.com/images/P/0140449132.01.L.jpg"
        assert items[0]["isbn"] == "0140449132"

    def test_a_copied_amazon_cover_keeps_its_isbn(self, infos):
        infos[20] = info(source_url="https://m.media-amazon.com/images/P/0140449132.01.L.jpg")
        items = covers.cover_manager_state(FakeEdition([20], ocaid=None, isbn10="0140449132"))["items"]
        assert [(i["id"], i["kind"], i["isbn"]) for i in items] == [("img:20", "amazon", "0140449132")]


def apply(doc, *, added=(), removed=(), user=None, **selection):
    return covers.apply_cover_changes(doc, added=list(added), removed=list(removed), user=user, ip="1.2.3.4", **selection)


class TestApplyCoverChanges:
    def test_picking_another_attached_image_reorders(self, infos, uploads):
        doc = FakeEdition([10, 11])
        assert apply(doc, image_id=11) == 11
        assert doc.covers == [11, 10]
        assert doc.saves == [("Update covers", "update-book-covers", None)]
        assert uploads == []

    def test_a_scan_is_copied_in_and_recorded_as_added(self, infos, uploads):
        doc = FakeEdition([10])
        assert apply(doc, suggestion="archive-title", user=web.storage(key="/people/ada")) == 500
        assert uploads == [{"source_url": f"{SCAN}/title", "author_key": "/people/ada", "ip": "1.2.3.4"}]
        assert doc.covers == [500, 10]
        assert doc.saves[0][1] == "add-cover"
        assert doc.saves[0][2] == {"url": f"{SCAN}/title"}

    def test_a_scan_already_copied_is_reused(self, infos, uploads):
        infos[20] = info(source_url=f"{SCAN}/cover")
        doc = FakeEdition([10, 20])
        assert apply(doc, suggestion="archive-cover") == 20
        assert uploads == []
        assert doc.covers == [20, 10]

    def test_uploads_attach_and_removals_detach(self, infos, uploads):
        infos[30] = info()
        infos[31] = info()
        doc = FakeEdition([10, 11])
        apply(doc, image_id=30, added=[30, 31], removed=[10])
        assert doc.covers == [30, 11, 31]
        assert doc.saves[0][1] == "add-cover"

    def test_an_upload_that_is_not_the_cover_is_still_an_add(self, infos, uploads):
        infos[30] = info()
        doc = FakeEdition([10])
        apply(doc, image_id=10, added=[30])
        assert doc.covers == [10, 30]
        assert doc.saves[0][0].endswith("/b/id/30-S.jpg")
        assert doc.saves[0][1] == "add-cover"

    def test_a_work_cover_comment_points_at_the_work_category(self, infos, uploads):
        infos[30] = info(olid="OL1W")
        doc = FakeWork([10])
        apply(doc, image_id=30, added=[30])
        assert doc.covers == [30, 10]
        assert doc.saves[0][0].endswith("/w/id/30-S.jpg")

    def test_an_edition_cover_is_attached_to_the_work_without_a_copy(self, infos, uploads):
        doc = FakeWork([10], edition_covers=[70])
        assert apply(doc, suggestion="edition-70") == 70
        assert uploads == []
        assert doc.covers == [70, 10]
        assert doc.saves[0][1] == "add-cover"

    def test_an_imported_copy_can_be_removed(self, infos, uploads):
        infos[20] = info(source_url=f"{SCAN}/cover")
        doc = FakeEdition([10, 20])
        apply(doc, image_id=10, removed=[20])
        assert doc.covers == [10]

    def test_the_selection_is_never_removed(self, infos, uploads):
        doc = FakeEdition([10, 11])
        apply(doc, image_id=11, removed=[11])
        assert doc.covers == [11, 10]

    def test_removing_every_image_leaves_no_cover(self, infos, uploads):
        doc = FakeEdition([10])
        assert apply(doc, removed=[10]) is None
        assert doc.covers == []
        assert doc.saves == [("Update covers", "update-book-covers", None)]

    def test_with_no_selection_the_first_image_left_is_the_cover(self, infos, uploads):
        doc = FakeEdition([10, 11])
        assert apply(doc, removed=[10]) == 11
        assert doc.covers == [11]

    def test_an_edit_made_while_the_images_were_stored_is_kept(self, infos, uploads):
        infos[30] = info()
        doc = FakeEdition([10])
        doc._site.get.return_value = latest = FakeEdition([10, 11])
        assert apply(doc, image_id=30, added=[30]) == 30
        doc._site._invalidate_cache.assert_called_once_with(["/books/OL1M"])
        assert latest.covers == [30, 10, 11]
        assert len(latest.saves) == 1
        assert doc.saves == []

    def test_a_scan_is_copied_before_the_record_is_read_again(self, infos, uploads):
        doc = FakeEdition([10])
        doc._site.get.side_effect = lambda key: FakeEdition([10, 11]) if uploads else doc
        assert apply(doc, suggestion="archive-title") == 500
        assert doc.saves == []

    def test_a_record_deleted_while_saving_is_refused(self, infos, uploads):
        doc = FakeEdition([10, 11])
        doc._site.get.return_value = web.storage(key=doc.key, type=web.storage(key="/type/delete"))
        with pytest.raises(ValueError, match="changed while saving"):
            apply(doc, image_id=11)
        assert doc.saves == []

    def test_a_replacement_keeps_its_reason(self, infos, uploads):
        doc = FakeEdition([10, 11])
        apply(doc, image_id=11, reason="other", reason_note="  Movie tie-in  ")
        assert doc.saves == [("Update covers", "update-book-covers", {"reason": "other", "reason_note": "Movie tie-in"})]

    def test_a_copied_replacement_keeps_its_reason_beside_the_url(self, infos, uploads):
        doc = FakeEdition([10])
        apply(doc, suggestion="archive-cover", reason="wrong")
        assert doc.saves[0][2] == {"url": f"{SCAN}/cover", "reason": "wrong"}

    def test_a_reason_without_a_new_cover_is_dropped(self, infos, uploads):
        infos[30] = info()
        doc = FakeEdition([10])
        apply(doc, image_id=10, added=[30], reason="wrong")
        assert doc.saves[0][2] == {"url": None}

    def test_rejects_an_unknown_reason_before_copying(self, infos, uploads):
        with pytest.raises(ValueError, match="Unknown reason"):
            apply(FakeEdition([10]), suggestion="archive-cover", reason="bored")
        assert uploads == []

    def test_no_change_saves_nothing(self, infos, uploads):
        doc = FakeEdition([10, 11])
        assert apply(doc, image_id=10, removed=[99]) == 10
        assert doc.saves == []

    @pytest.mark.parametrize(
        ("selection", "added", "error"),
        [
            ({"image_id": 99}, [], "not one of /books/OL1M's images"),
            ({"suggestion": "nope"}, [], "Unknown suggestion"),
            ({"suggestion": "wikidata"}, [], "Unknown suggestion"),  # an author's, not an edition's
        ],
    )
    def test_rejects_images_that_are_not_this_books(self, infos, uploads, selection, added, error):
        with pytest.raises(ValueError, match=error):
            apply(FakeEdition([10]), added=added, **selection)

    def test_an_unreachable_coverstore_is_not_a_missing_copy(self, uploads, monkeypatch):
        def timeout(self, fetch_author=True, **kwargs):
            if kwargs.get("strict"):
                raise requests.Timeout

        monkeypatch.setattr(Image, "info", timeout)
        with pytest.raises(RuntimeError, match="didn't answer"):
            apply(FakeEdition([10]), suggestion="archive-cover")
        assert uploads == []

    def test_a_failed_copy_raises(self, infos, monkeypatch):
        monkeypatch.setattr(covers, "upload_to_coverstore", lambda *a, **k: web.storage(code=3, message="Invalid URL"))
        with pytest.raises(RuntimeError, match="Invalid URL"):
            apply(FakeEdition([10]), suggestion="archive-cover")


class TestCheckSelection:
    @pytest.mark.parametrize("selection", [{}, {"image_id": 10}, {"suggestion": "archive-title"}])
    def test_accepts_the_records_own(self, selection):
        covers.check_selection(FakeEdition([10]), **selection)

    @pytest.mark.parametrize(("selection", "error"), [({"image_id": 99}, "not one of"), ({"suggestion": "wikidata"}, "Unknown suggestion")])
    def test_rejects_others(self, selection, error):
        with pytest.raises(ValueError, match=error):
            covers.check_selection(FakeEdition([10]), **selection)


class TestImageValidator:
    @staticmethod
    def png(side):
        data = io.BytesIO()
        PILImage.new("1", (side, side)).save(data, "PNG")
        data.seek(0)
        return data

    def test_accepts_an_image(self):
        covers.image_validator().validate_image(self.png(100))

    @pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
    def test_rejects_a_small_file_with_too_many_pixels(self):
        # 144 megapixels: over Pillow's limit, where it warns, but under twice the limit, where it raises.
        bomb = self.png(12000)
        assert bomb.getbuffer().nbytes < 100_000
        with pytest.raises(ValueError, match="too many pixels"):
            covers.image_validator().validate_image(bomb)


class TestCopyScanCover:
    @pytest.fixture(autouse=True)
    def request_ip(self, monkeypatch):
        monkeypatch.setattr(web.ctx, "ip", "1.2.3.4", raising=False)

    def copy(self, doc):
        return covers.copy_scan_cover(doc, user=web.storage(key="/people/ada"))

    def test_a_book_that_never_had_a_cover_gets_its_scan(self, infos, uploads):
        doc = FakeEdition(None)
        assert self.copy(doc) == 500
        assert uploads == [{"source_url": f"{SCAN}/cover", "author_key": "/people/ada", "ip": "1.2.3.4"}]
        assert doc.covers == [500]
        assert doc.saves[0][1] == "add-cover"

    def test_covers_removed_on_purpose_stay_removed(self, infos, uploads):
        assert self.copy(FakeEdition([])) is None
        assert uploads == []

    def test_a_book_with_a_cover_is_left_alone(self, infos, uploads):
        assert self.copy(FakeEdition([10])) is None
        assert uploads == []

    def test_a_book_without_a_scan_is_left_alone(self, infos, uploads):
        assert self.copy(FakeEdition(None, ocaid=None)) is None
        assert uploads == []

    def test_a_failed_copy_leaves_the_book_as_it_was(self, infos, monkeypatch):
        monkeypatch.setattr(covers, "upload_to_coverstore", lambda *args, **kwargs: web.storage(error="404 Not Found"))
        doc = FakeEdition(None)
        assert self.copy(doc) is None
        assert doc.saves == []

    def test_a_failed_save_leaves_the_edit_alone(self, infos, uploads, monkeypatch):
        doc = FakeEdition(None)

        def conflict(*args, **kwargs):
            raise ClientException("409 Conflict", "conflict")

        monkeypatch.setattr(doc, "_save", conflict)
        assert self.copy(doc) is None
