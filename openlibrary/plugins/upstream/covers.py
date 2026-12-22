"""Handle book cover/author photo upload."""

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from logging import getLogger

import requests
import web
from PIL import Image as PILImage

from infogami.infobase.client import ClientException
from infogami.utils import delegate
from openlibrary import accounts
from openlibrary.plugins.upstream.models import Image
from openlibrary.plugins.upstream.utils import (
    get_coverstore_public_url,
    get_coverstore_url,
    get_language_name,
    render_template,
)
from openlibrary.utils import server_timing
from openlibrary.utils.request_context import get_request_lang, site

logger = getLogger("openlibrary.plugins.upstream.covers")


def setup():
    pass


class image_validator:
    def __init__(self):
        self.max_file_size = 10 * 1024 * 1024  # 10 MB
        self.allowed_extensions = {".jpg", ".jpeg", ".gif", ".png", ".webp"}

    def validate_size(self, file_data):
        file_size = len(file_data.read())
        file_data.seek(0)
        if file_size > self.max_file_size:
            raise ValueError("File size exceeds 10MB limit")

    def validate_extension(self, filename):
        file_extension = os.path.splitext(filename)[1].lower()
        if file_extension not in self.allowed_extensions:
            raise ValueError("Unsupported file extension")

    def validate_image(self, file_data):
        try:
            image = PILImage.open(file_data)
            # Pillow only warns up to twice its pixel limit, and a tiny file that size still takes hundreds of megabytes to decode.
            if image.width * image.height > PILImage.MAX_IMAGE_PIXELS:
                raise ValueError("Image has too many pixels")
            image.verify()
            file_data.seek(0)
        # A truncated or corrupt file fails verify() with OSError or SyntaxError, not only UnidentifiedImageError.
        except (OSError, SyntaxError, PILImage.DecompressionBombError) as e:
            raise ValueError("Not a valid image file") from e


def upload_to_coverstore(category: str, olid: str, *, data=None, source_url: str = "", author_key: str | None = None, ip: str | None = None) -> web.storage:
    """Store an image in the coverstore, from file data or a URL it downloads; returns its JSON reply."""
    params = {"author": author_key, "source_url": source_url, "olid": olid, "ip": ip}
    upload_url = f"{get_coverstore_url()}/{category}/upload2"
    if upload_url.startswith("//"):
        upload_url = "http:" + upload_url
    try:
        with server_timing.timed("coverstore-upload") as call:
            response = requests.post(upload_url, data=params, files={"data": data}, timeout=30)
            call.failed = response.status_code >= 500
        return web.storage(response.json())
    # Coverstore down, slow, or answering with an HTML error page.
    except (requests.RequestException, ValueError) as e:
        logger.exception("Covers upload failed")
        return web.storage({"error": str(e), "unavailable": True})


# The cover manager dialog: every image attached to a book or author, plus
# suggestions (Internet Archive scans, Amazon, Wikidata) that stay listed
# whether or not they've been used.

# Amazon's product id for a book is its ISBN-10; it answers with a 1x1 GIF when it has no cover.
AMAZON_COVER = "https://m.media-amazon.com/images/P/{isbn10}.01.L.jpg"

# Why a member replaced a cover, stored on the edit so the same problem can be found on other books.
REPLACE_REASONS = ("wrong", "better", "not_front", "other")

MAX_EDITION_SUGGESTIONS = 6


@dataclass(frozen=True)
class Suggestion:
    """An image that can become the cover without an upload."""

    name: str
    kind: str
    source_url: str
    thumb: str
    isbn: str | None = None
    # An image already in the coverstore, attached as is instead of copied from `source_url`.
    image_id: int | None = None
    details: tuple[str, ...] = ()


class RecordImages:
    """How one record type keeps its images: coverstore category, suggestions, and the edit a save writes."""

    category: str
    # The suggestion a record with no image of its own shows instead, and the dialog picks for it.
    fallback: str | None = None

    def images(self, doc) -> list[Image]:
        raise NotImplementedError

    def suggestions(self, doc) -> list[Suggestion]:
        return []

    def save(self, doc, ids: list[int], *, new_id: int | None = None, url: str | None = None, reason: dict | None = None) -> None:
        """Store `ids` as the record's images; `new_id` is an image this edit added, `url` where it was copied from."""
        raise NotImplementedError


class BookImages(RecordImages):
    def images(self, doc) -> list[Image]:
        return doc.get_covers()

    def save(self, doc, ids, *, new_id=None, url=None, reason=None):
        doc.covers = ids
        if new_id:
            # Recent changes renders an add-cover comment as the cover's thumbnail.
            doc._save(f"{get_coverstore_public_url()}/{self.category}/id/{new_id}-S.jpg", action="add-cover", data={"url": url} | (reason or {}))
        else:
            doc._save("Update covers", action="update-book-covers", data=reason)


class EditionImages(BookImages):
    category = "b"
    fallback = "archive-cover"

    def suggestions(self, doc):
        found = []
        if isbn10 := doc.get_isbn10():
            url = AMAZON_COVER.format(isbn10=isbn10)
            found.append(Suggestion("amazon", "amazon", url, url, isbn=isbn10))
        if doc.ocaid:
            base = f"https://archive.org/download/{doc.ocaid}/page"
            found += [Suggestion(f"archive-{page}", f"archive_{page}", f"{base}/{page}", f"{base}/{page}_w360.jpg") for page in ("cover", "title")]
        return found


class WorkImages(BookImages):
    category = "w"

    def images(self, doc):
        return doc.get_covers(use_solr=False)

    def suggestions(self, doc):
        # A work can have hundreds of edition covers; a few are enough to pick from, and each is a thumbnail to load.
        return [
            Suggestion(
                f"edition-{cover.id}",
                "edition",
                "",
                cover.url("M"),
                image_id=cover.id,
                details=tuple(d for d in ((edition.get("publishers") or [""])[0], edition.get("publish_date") or "") if d),
            )
            for edition, cover in doc.get_edition_covers()[:MAX_EDITION_SUGGESTIONS]
        ]


class AuthorImages(RecordImages):
    category = "a"

    def images(self, doc):
        return doc.get_photos()

    def suggestions(self, doc):
        wikidata = doc.wikidata()
        urls = wikidata.get_image_urls() if wikidata else []
        return [Suggestion("wikidata", "wikidata", urls[0], f"{urls[0]}?width=360")] if urls else []

    def save(self, doc, ids, *, new_id=None, url=None, reason=None):
        doc.photos = ids
        if new_id:
            doc._save("Added new photo", action="add-photo", data={"url": url} | (reason or {}))
        else:
            doc._save("Update photos", action="update-author-photos", data=reason)


IMAGE_KINDS: dict[str, RecordImages] = {"/type/edition": EditionImages(), "/type/work": WorkImages(), "/type/author": AuthorImages()}


def _strict_info(img: Image) -> web.storage | None:
    """Metadata a save decides on: None only when the coverstore has no such image."""
    try:
        return img.info(fetch_author=False, timeout=10, strict=True)
    except (requests.RequestException, OSError) as e:
        logger.exception("Coverstore lookup failed for image %s", img.id)
        raise RuntimeError("The coverstore didn't answer") from e


def _fetch_infos(images: list[Image], *, strict: bool = False) -> dict[int, web.storage]:
    """Coverstore metadata for each image, fetched in parallel; images it can't describe are left out.

    `strict` raises RuntimeError when the coverstore can't answer, instead of leaving the image out.
    """
    if not images:
        return {}
    lookup = _strict_info if strict else lambda img: img.info(fetch_author=False)
    with ThreadPoolExecutor(max_workers=min(len(images), 8)) as pool:
        infos = list(pool.map(lookup, images))
    return {img.id: info for img, info in zip(images, infos) if info}


def _imported(images: list[Image], infos: dict[int, web.storage]) -> dict[str, Image]:
    """Attached images by the URL they were copied from, so a used suggestion shows as its copy."""
    return {infos[img.id].source_url: img for img in images if img.id in infos and infos[img.id].source_url}


def image_item(img: Image, *, info: web.storage | None = None, added_by=None, kind: str = "upload") -> dict:
    """One attached (or just uploaded) image as the dialog lists it; `added_by` is a user or author record."""
    return {
        "id": f"img:{img.id}",
        "kind": kind,
        "image_id": img.id,
        "thumb": img.url("M"),
        "preview": img.url("L"),
        "added_by": {"key": added_by.key, "name": added_by.displayname or added_by.key.split("/")[-1]} if added_by else None,
        "created": info.created.isoformat() if info else None,
        "width": info.get("width") if info else None,
        "height": info.get("height") if info else None,
    }


def cover_manager_state(doc) -> dict:
    kind = IMAGE_KINDS[doc.type.key]
    images = kind.images(doc)
    infos = _fetch_infos(images)
    author_keys = {info.author for info in infos.values() if info.author and info.author != "None"}
    authors = {a.key: a for a in doc._site.get_many(list(author_keys))} if author_keys else {}

    def item(img: Image, **extra) -> dict:
        info = infos.get(img.id)
        return image_item(img, info=info, added_by=info and authors.get(info.author), **extra)

    imported = _imported(images, infos)
    items, merged = [], set()
    for s in kind.suggestions(doc):
        extra = ({"isbn": s.isbn} if s.isbn else {}) | ({"details": list(s.details)} if s.details else {})
        if s.source_url and (img := imported.get(s.source_url)):
            merged.add(img.id)
            items.append(item(img, kind=s.kind) | extra)
        else:
            items.append({"id": f"suggestion:{s.name}", "kind": s.kind, "suggestion": s.name, "thumb": s.thumb} | extra)
    items += [item(img) for img in images if img.id not in merged]

    ids = {item["id"] for item in items}
    current = f"img:{images[0].id}" if images else None
    if current not in ids:
        current = None
    # Not the current cover: until it's saved, the scan is only shown in place of one.
    suggested = f"suggestion:{kind.fallback}" if not images and kind.fallback else None
    if suggested not in ids:
        suggested = None
    state = {"key": doc.key, "current": current, "suggested": suggested, "items": items}
    if doc.type.key == "/type/edition":
        state["edition"] = edition_summary(doc)
    return state


def edition_summary(edition) -> dict:
    """What tells an edition apart from the work's others, for the dialog to name the one it is changing."""
    year = edition.get_publish_year()
    authors = []
    for a in edition.get_authors():
        if a and a.get("name") and a.name not in authors:
            authors.append(a.name)
    user_lang = get_request_lang()
    return {
        "title": edition.get_title(),
        "authors": authors,
        "publishers": list(edition.get("publishers") or []),
        "year": str(year) if year else None,
        "format": edition.get("physical_format") or None,
        "languages": [name for lang in edition.get("languages") or [] if (name := get_language_name(lang, user_lang))],
    }


def check_selection(doc, *, image_id: int | None = None, suggestion: str | None = None) -> None:
    """Raise ValueError when `image_id` or `suggestion` isn't one of `doc`'s, so a save can fail before storing new files."""
    kind = IMAGE_KINDS[doc.type.key]
    if suggestion is not None and not any(s.name == suggestion for s in kind.suggestions(doc)):
        raise ValueError(f"Unknown suggestion {suggestion}")
    if image_id is not None and image_id not in [img.id for img in kind.images(doc)]:
        raise ValueError(f"Image {image_id} is not one of {doc.key}'s images")


def apply_cover_changes(
    doc,
    *,
    image_id: int | None = None,
    suggestion: str | None = None,
    added: list[int],
    removed: list[int],
    user,
    ip: str,
    reason: str | None = None,
    reason_note: str = "",
) -> int | None:
    """Make `image_id` (or a copy of `suggestion`) the cover, attach `added` and detach `removed`; returns the cover id.

    `added` must be images this request just stored for `doc`; they aren't checked again. With no `image_id` or
    `suggestion`, the first image left becomes the cover, or the record has none.
    `reason` says why the old cover was replaced, and is kept on the edit only when the cover changes.

    Raises ValueError for an image that isn't this record's to pick, and RuntimeError when the coverstore fails.
    """
    kind = IMAGE_KINDS[doc.type.key]
    reason_data = _reason_data(reason, reason_note) if reason is not None else None
    olid = doc.key.split("/")[-1]

    selected_id: int | None = None
    imported_from = None
    # A suggestion attached as is: an image the record didn't have, so its edit is an add.
    picked = False
    if suggestion is not None:
        if not (s := next((s for s in kind.suggestions(doc) if s.name == suggestion), None)):
            raise ValueError(f"Unknown suggestion {suggestion}")
        images = kind.images(doc)
        if s.image_id:
            selected_id = s.image_id
            picked = True
        elif img := _imported(images, _fetch_infos(images, strict=True)).get(s.source_url):
            selected_id = img.id
        else:
            result = upload_to_coverstore(kind.category, olid, source_url=s.source_url, author_key=user and user.key, ip=ip)
            if not result.get("id"):
                raise RuntimeError(result.get("message") or result.get("error") or "Upload failed")
            selected_id = int(result.id)
            imported_from = s.source_url

    # A save replaces the whole record, and storing the images above took seconds: an edit made meanwhile would be written back out.
    doc = _latest(doc)
    current_ids = [img.id for img in kind.images(doc)]
    added = [i for i in dict.fromkeys(added) if i not in current_ids]
    if suggestion is None and image_id is not None:
        if image_id not in current_ids and image_id not in added:
            raise ValueError(f"Image {image_id} is not one of {doc.key}'s images")
        selected_id = image_id

    removed_ids = set(removed) - {selected_id}
    first = [selected_id] if selected_id is not None else []
    new_ids = [i for i in dict.fromkeys([*first, *current_ids, *added]) if i not in removed_ids]
    if new_ids != current_ids:
        new_id = selected_id if imported_from or picked or selected_id in added else next((i for i in added if i not in removed_ids), None)
        replaced = current_ids[:1] != new_ids[:1]
        kind.save(doc, new_ids, new_id=new_id, url=imported_from, reason=reason_data if replaced else None)
    return new_ids[0] if new_ids else None


def copy_scan_cover(edition, *, user) -> int | None:
    """Copy an edition's Internet Archive scan cover onto it, if it has a scan and has never had a cover; returns the cover id.

    An edition whose `covers` is present but empty had them removed on purpose, so it's left alone.
    """
    if edition.type.key != "/type/edition" or not edition.get("ocaid") or edition.get("covers") is not None:
        return None
    try:
        return apply_cover_changes(edition, suggestion="archive-cover", added=[], removed=[], user=user, ip=web.ctx.get("ip", ""))
    # A scan still being processed has no cover page yet, and the copy's own save can conflict; the book's edit is already saved.
    except RuntimeError, ValueError, ClientException:
        logger.warning("Couldn't copy the scan cover onto %s", edition.key, exc_info=True)
        return None


def _latest(doc):
    """`doc` as stored now, past the site's cache of it."""
    doc._site._invalidate_cache([doc.key])
    latest = doc._site.get(doc.key)
    if not latest or latest.type.key != doc.type.key:
        raise ValueError(f"{doc.key} changed while saving")
    return latest


def _reason_data(reason: str, note: str) -> dict:
    if reason not in REPLACE_REASONS:
        raise ValueError(f"Unknown reason {reason}")
    return {"reason": reason, "reason_note": note.strip()} if note.strip() else {"reason": reason}


class add_cover(delegate.page):
    """POST-only: openlibrary-client and BWBCoverBot post here and look for "Saved!"."""

    path = r"(/books/OL\d+M)/add-cover"
    kind: RecordImages = IMAGE_KINDS["/type/edition"]

    def POST(self, key):
        book = site.get().get(key)
        if not book:
            raise web.notfound("")

        user = accounts.get_current_user()
        if user and user.is_read_only():
            raise web.forbidden(message="Patron not permitted to upload images")

        i = web.input(file={}, url="")

        # remove references to field storage objects
        web.ctx.pop("_fieldstorage", None)

        # requests sends every `files=` entry as a file part, so a plain `url` field arrives as bytes.
        if isinstance(i.url, bytes):
            i.url = i.url.decode("utf-8")

        data = self.upload(key, i)

        if not (coverid := data.get("id")):
            raise web.badrequest(data.get("message") or data.get("error") or "Upload failed")
        self.save(book, coverid, url=i.url)
        return render_template("covers/saved", Image(site.get(), self.kind.category, coverid))

    def upload(self, key, i):
        """Uploads a cover to coverstore and returns the response."""
        olid = key.split("/")[-1]

        # openlibrary-client's add_bookcover sends an empty file part alongside `url`.
        if (file_data := getattr(i.file, "file", None)) and file_data.read(1):
            file_data.seek(0)
            filename = i.file.filename

            validator = image_validator()
            try:
                validator.validate_extension(filename)
                validator.validate_size(file_data)
                validator.validate_image(file_data)
            except ValueError as e:
                return web.storage({"error": str(e)})

            data = file_data
        else:
            data = None

        if i.url and i.url.strip() == "https://":
            i.url = ""

        user = accounts.get_current_user()
        return upload_to_coverstore(self.kind.category, olid, data=data, source_url=i.url, author_key=user and user.key, ip=web.ctx.ip)

    def save(self, doc, coverid, url=None):
        self.kind.save(doc, [coverid] + [image.id for image in self.kind.images(doc)], new_id=coverid, url=url)


class add_work_cover(add_cover):
    path = r"(/works/OL\d+W)/add-cover"
    kind = IMAGE_KINDS["/type/work"]


class add_photo(add_cover):
    path = r"(/authors/OL\d+A)/add-photo"
    kind = IMAGE_KINDS["/type/author"]
