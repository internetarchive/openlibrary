"""Saving an author's photo from a Tasks page: an upload, or the photo their Wikidata item names."""

import pytest
import web

from openlibrary.contribute import save

COMMONS = "https://commons.wikimedia.org/wiki/Special:FilePath/An_Author.jpg"


class FakeAuthor:
    key = "/authors/OL1A"

    def __init__(self, image_urls=(), photos=()):
        self.image_urls = list(image_urls)
        self.photos = list(photos)
        self.saved = []

    def wikidata(self, fetch_missing=False):
        return web.storage(get_image_urls=lambda: self.image_urls) if self.image_urls else None

    def get_photos(self):
        return [web.storage(id=p) for p in self.photos]

    def _save(self, comment, action, data):
        self.saved.append((comment, action, data))


@pytest.fixture
def uploads(monkeypatch):
    """What reached the coverstore, in place of it: ``(author key, file, url)`` per upload. It answers with photo 77."""
    sent = []

    class FakeAddPhoto:
        def upload(self, key, i):
            sent.append((key, i.file, i.url))
            return web.storage(id=77)

    monkeypatch.setattr(save, "add_photo", FakeAddPhoto)
    return sent


def test_an_upload_goes_first_on_the_author_as_a_tasks_edit(uploads):
    author, file = FakeAuthor(photos=[5]), web.storage(filename="me.jpg")
    save.save_photo(author, file, initiative="faces")
    assert uploads == [("/authors/OL1A", file, "")]
    assert author.photos == [77, 5]
    assert author.saved == [("Added new photo", "add-photo", {"source": "contribute", "field": "photos", "initiative": "faces"})]


def test_the_suggested_photo_is_copied_from_wikimedia_commons_and_the_edit_says_from_where(uploads):
    author = FakeAuthor(image_urls=[COMMONS, "https://commons.wikimedia.org/wiki/Special:FilePath/Another.jpg"])
    save.save_photo(author, {}, suggested=True)
    assert uploads == [("/authors/OL1A", None, COMMONS)]
    assert author.saved[0][2] == {"source": "contribute", "field": "photos", "url": COMMONS}


@pytest.mark.parametrize(("author", "suggested"), [(FakeAuthor(), True), (FakeAuthor(image_urls=[COMMONS]), False)])
def test_nothing_is_saved_without_an_image_to_save(uploads, author, suggested):
    with pytest.raises(save.InvalidAnswer):
        save.save_photo(author, {}, suggested=suggested)
    assert (uploads, author.saved) == ([], [])


def test_an_image_the_coverstore_refuses_is_not_put_on_the_author(monkeypatch):
    monkeypatch.setattr(save, "add_photo", lambda: web.storage(upload=lambda key, i: web.storage(error="not an image")))
    author = FakeAuthor()
    with pytest.raises(save.InvalidAnswer):
        save.save_photo(author, web.storage(filename="notes.txt"))
    assert author.saved == []
