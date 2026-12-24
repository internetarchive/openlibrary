"""Helper functions used by the List model."""

import asyncio
import contextlib
import logging
import re
import typing
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property
from typing import Literal, NotRequired, TypedDict, cast

import web

from infogami import config  # noqa: F401 side effects may be needed
from infogami.infobase import client, common  # noqa: F401 side effects may be needed
from infogami.utils import (
    stats,  # noqa: F401 side effects may be needed
    types,
)
from openlibrary.core import cache, infobase_async
from openlibrary.core import helpers as h
from openlibrary.core.models import (
    Image,
    ListSeedMetadata,
    Subject,
    Thing,
    ThingKey,
    ThingReferenceDict,
    WorkSeriesEdgeDB,
    does_seed_have_metadata,
    update_list_seed_metadata,
)
from openlibrary.core.stored_documents import StoredList, StoredSeed, StoredUser, StoredValue
from openlibrary.plugins.upstream.models import (
    Author,
    Changeset,
    Edition,
    User,
    Work,
)
from openlibrary.plugins.upstream.utils import get_markdown
from openlibrary.plugins.worksearch.search import get_solr
from openlibrary.plugins.worksearch.subjects import get_subject, get_subject_async
from openlibrary.utils.request_context import site
from openlibrary.utils.solr import Solr

logger = logging.getLogger("openlibrary.lists.model")


SeedSubjectString = str
"""
When a subject is added to a list, it's added as a string like:
- "subject:foo"
- "person:floyd_heywood"
"""


class AnnotatedSeedDict(ListSeedMetadata):
    thing: ThingReferenceDict


class AnnotatedSeed(ListSeedMetadata):
    thing: Thing


AnnotatedSeedThing = Thing
"""
Note: This isn't a real `Thing` type! This will never be constructed
or returned. It's just here to illustrate that when we get seeds from
the db, they're wrapped in this weird `Thing` object, which will have
a _data field that is the raw JSON data. That JSON data will conform
to the `AnnotatedSeed` type.

It has the same fields as an `AnnotatedSeed`, though.
"""


class ListDict(TypedDict):
    key: str
    name: NotRequired[str]
    description: NotRequired[str]
    seeds: NotRequired[list[ThingReferenceDict | SeedSubjectString | AnnotatedSeedDict]]


class ListSummary(TypedDict):
    """A list or series as the list APIs return it."""

    url: str
    full_url: str
    name: str
    seed_count: int
    last_update: str | None  # when any of its seeds was last modified, in ISO format


@dataclass(frozen=True)
class ListPreview:
    """What a list's preview card (search results, a user's lists) shows, ready to render."""

    key: str
    name: str
    cover_url: str
    owner_key: str | None
    owner_name: str  # truncated for the byline; empty if the owner has no name
    is_owner: bool  # the viewer owns this list, so the byline says "You"
    item_count: int
    modified: str  # relative or localized date, as text
    description_html: str  # rendered markdown, trusted HTML; empty without a description


PATRON_SHOWCASE_TTL = 60 * 10


def patron_showcase_cache_key(key: str) -> str:
    return f"core.patron_lists.{key}"


def get_list_owner_key(key: str) -> str | None:
    match = re.match(r"(/people/[^/]+)/lists/OL\d+L", key)
    return match.group(1) if match else None


_IMAGE_CATEGORIES = {"/type/work": "w", "/type/edition": "b", "/type/author": "a"}


async def get_patron_showcase_async(lst: ListDict) -> dict:
    """Load a list preview with the same stored seeds and cache entry as the legacy carousel."""
    cache_key = patron_showcase_cache_key(lst["key"])
    if cached := (await cache.shared_get_multi([cache_key])).get(cache_key):
        return cached

    seeds = lst.get("seeds", [])
    preview_seeds = seeds[:3]
    references = {index: _seed_key(seed) for index, seed in enumerate(preview_seeds) if isinstance(seed, dict)}
    documents = cast(dict[str, StoredSeed], await infobase_async.get_many(references.values()) if references else {})
    covers: list[str | Literal[False]] = []
    for index, seed in enumerate(preview_seeds):
        if isinstance(seed, str):
            subject = await get_subject_async(f"/subjects/{seed.removeprefix('subject:')}", request_label="LIST_SEED_SUBJECT", raise_on_error=False)
            cover = subject.get_default_cover()
        else:
            document = documents.get(references[index])
            cover_id = _cover_id(document)
            cover = Image(None, _IMAGE_CATEGORIES[document["type"]["key"]], cover_id) if document and cover_id else None
        covers.append(cover.url("s") if cover else False)

    showcase = {"title": lst.get("name") or "Unnamed List", "count": len(seeds), "covers": covers}
    await cache.shared_set_multi({cache_key: showcase}, PATRON_SHOWCASE_TTL)
    return showcase


async def _get_lists(keys: list[str]) -> list[StoredList]:
    """The lists and series in ``keys``, in that order, leaving out any that are deleted."""
    documents = cast(dict[str, StoredList], await infobase_async.get_many(keys))
    return [doc for key in keys if (doc := documents.get(key)) and doc["type"]["key"] in ("/type/list", "/type/series")]


async def get_list_summaries(keys: list[str]) -> list[ListSummary]:
    """A summary of each list and series in ``keys``, leaving out any that are deleted. A page of lists can hold tens of
    thousands of seeds, so their documents are never loaded, only when they were last modified."""
    lists = await _get_lists(keys)
    series_keys = [lst["key"] for lst in lists if lst["type"]["key"] == "/type/series"]
    series_works = await infobase_async.get_referrers(series_keys, "/type/work", "series.series", Series.SEED_LIMIT)

    seeds: dict[ThingKey, list[ThingReferenceDict | AnnotatedSeedDict | SeedSubjectString]] = {
        lst["key"]: [{"key": key} for key in series_works.get(lst["key"], [])] if lst["key"] in series_keys else lst.get("seeds", []) for lst in lists
    }
    # Subject seeds are strings, and have no last_modified
    seed_keys = {key: [_seed_key(seed) for seed in list_seeds if not isinstance(seed, str)] for key, list_seeds in seeds.items()}
    last_modified = await infobase_async.get_last_modified({key for keys in seed_keys.values() for key in keys})

    summaries: list[ListSummary] = []
    for lst in lists:
        seed_updates = [last_modified[key] for key in seed_keys[lst["key"]] if key in last_modified]
        summaries.append(
            {
                "url": lst["key"],
                "full_url": f"{lst['key']}/{h.urlsafe(lst.get('name') or 'unnamed')}",
                "name": lst.get("name") or "",
                "seed_count": len(seeds[lst["key"]]),
                "last_update": max(seed_updates).isoformat() if seed_updates else None,
            }
        )
    return summaries


CARD_COVER_SEEDS = 25
"""How many of a list's first seeds are checked for a cover to put on its card. Old lists can start with many merged works,
which are redirects and have none."""


async def get_list_cards(keys: list[str], current_user_key: str | None = None) -> list[ListPreview]:
    """The card of each list and series in ``keys``, leaving out any that are deleted; ``current_user_key`` is the viewer's,
    if logged in."""
    lists = await _get_lists(keys)
    series_keys = [lst["key"] for lst in lists if lst["type"]["key"] == "/type/series"]
    series_works = await infobase_async.get_referrers(series_keys, "/type/work", "series.series", Series.SEED_LIMIT)

    seeds: dict[ThingKey, list[ThingKey | SeedSubjectString]] = {
        lst["key"]: [seed if isinstance(seed, str) else _seed_key(seed) for seed in lst.get("seeds", [])] for lst in lists if lst["key"] not in series_keys
    }
    owner_keys = {lst["key"]: owner_key for lst in lists if (owner_key := get_list_owner_key(lst["key"]))}
    # A series' works are all needed, to put them in order
    needed = {key for list_seeds in seeds.values() for key in list_seeds[:CARD_COVER_SEEDS] if key.startswith("/")}
    needed.update(owner_keys.values(), *series_works.values())
    things = await infobase_async.get_many(needed)
    owners = cast(dict[str, StoredUser], things)
    seed_documents = cast(dict[str, StoredSeed], things)
    for key in series_keys:
        seeds[key] = _sorted_series_works(key, [seed_documents[work] for work in series_works.get(key, []) if work in things])

    covers = await asyncio.gather(*(_card_cover_id(lst, seeds[lst["key"]][:CARD_COVER_SEEDS], seed_documents) for lst in lists))
    return [
        _list_card(
            key=lst["key"],
            name=lst.get("name"),
            description=_text(lst.get("description")),
            last_modified=datetime.fromisoformat(lst["last_modified"]["value"]),
            item_count=len(seeds[lst["key"]]),
            cover=Image(None, "b", cover_id) if cover_id else None,
            owner=(owner["key"], owner.get("displayname") or owner["key"].split("/")[-1]) if (owner := owners.get(owner_keys.get(lst["key"], ""))) else None,
            current_user_key=current_user_key,
        )
        for lst, cover_id in zip(lists, covers, strict=True)
    ]


async def _card_cover_id(lst: StoredList, seeds: list[ThingKey | SeedSubjectString], documents: dict[str, StoredSeed]) -> int | None:
    """The list's own cover, or the first one among ``seeds``. Only the first subject is looked up, as each takes a Solr query."""
    if cover_id := lst.get("cover"):
        return cover_id
    for seed in seeds:
        if not seed.startswith("/"):
            subject = await get_subject_async(f"/subjects/{seed.removeprefix('subject:')}", request_label="LIST_SEED_SUBJECT", raise_on_error=False)
            return (cover := subject.get_default_cover()) and cover.id
        if cover_id := _cover_id(documents.get(seed)):
            return cover_id
    return None


def _cover_id(document: StoredSeed | None) -> int | None:
    """The first cover of a work or edition, or photo of an author."""
    if not document or not (category := _IMAGE_CATEGORIES.get(document["type"]["key"])):
        return None
    cover_ids = document.get("photos", []) if category == "a" else document.get("covers", [])
    return next((cover_id for cover_id in cover_ids if cover_id and cover_id > 0), None)


def _sorted_series_works(series_key: str, works: list[StoredSeed]) -> list[ThingKey]:
    """The keys of the ``works`` that are in the series, in its order."""
    positions = {
        work["key"]: edge.get("position") for work in works if (edge := next((e for e in work.get("series", []) if e["series"]["key"] == series_key), None))
    }
    return sorted(positions, key=lambda key: _position_sort_key(positions[key], key))


def _text(value: str | StoredValue | None) -> str:
    """A stored text property, which is a plain string or a ``/type/text`` dict."""
    return (value["value"] if isinstance(value, dict) else value) or ""


def _list_card(
    *,
    key: str,
    name: str | None,
    description: str | None,
    last_modified: datetime,
    item_count: int,
    cover: Image | None,
    owner: tuple[str, str] | None,
    current_user_key: str | None,
) -> ListPreview:
    """``owner`` is the owner's key and name."""
    owner_key, owner_name = owner or (None, "")
    return ListPreview(
        key=key,
        name=name or "",
        cover_url=cover.url("M") if cover else "/static/images/icons/avatar_book-sm.png",
        owner_key=owner_key,
        owner_name=h.truncate(owner_name, 40),
        is_owner=bool(owner_key and owner_key == current_user_key),
        item_count=item_count,
        modified=h.datestr(last_modified),
        description_html=get_markdown(description, macros=False).convert() if description else "",
    )


def _seed_key(seed: ThingReferenceDict | AnnotatedSeedDict) -> ThingKey:
    """The key of a stored seed that isn't a subject."""
    return cast(AnnotatedSeedDict, seed)["thing"]["key"] if "thing" in seed else cast(ThingReferenceDict, seed)["key"]


class List(Thing):
    """Class to represent /type/list objects in OL.

    List contains the following properties, theoretically:
        * cover - id of the book cover. Picked from one of its editions.
        * tags - list of tags to describe this list.
    """

    name: str | None
    """Name of the list"""

    description: str | None
    """Detailed description of the list (markdown)"""

    seeds: list[Thing | SeedSubjectString | AnnotatedSeedThing]
    """Members of the list. Either references or subject strings."""

    def url(self, suffix="", **params):
        return self.get_url(suffix, **params)

    def get_url_suffix(self):
        return self.name or "unnamed"

    def get_owner(self) -> User | None:
        if key := get_list_owner_key(self.key):
            return cast(User, self._site.get(key))
        else:
            return None

    def get_cover(self):
        """Returns a cover object."""
        return self.cover and Image(self._site, "b", self.cover)

    def card(self, current_user_key: str | None = None) -> ListPreview:
        """The values for this list's card (search results, a user's lists); ``current_user_key`` is the viewer's, if logged in."""
        owner = self.get_owner()
        return _list_card(
            key=self.key,
            name=self.name,
            description=self.description,
            last_modified=self.last_modified,
            item_count=len(self.seeds),
            cover=self.get_cover() or self.get_default_cover(),
            owner=(owner.key, owner.name) if owner else None,
            current_user_key=current_user_key,
        )

    def get_tags(self):
        """Returns tags as objects.

        Each tag object will contain name and url fields.
        """
        return [web.storage(name=t, url=self.key + "/tags/" + t) for t in self.tags]

    def add_seed(self, seed: ThingReferenceDict | AnnotatedSeedDict | SeedSubjectString):
        """Adds a new seed to this list."""
        seed_object = Seed.from_json(self, seed)

        if self._index_of_seed(seed_object.key) >= 0:
            return False
        else:
            self.seeds = self.seeds or []
            self.seeds.append(seed_object.to_db())
            return True

    def remove_seed(self, seed: ThingReferenceDict | AnnotatedSeedDict | SeedSubjectString):
        """Removes a seed for the list."""
        seed_key = Seed.from_json(self, seed).key
        if (index := self._index_of_seed(seed_key)) >= 0:
            self.seeds.pop(index)
            return True
        else:
            return False

    def _index_of_seed(self, seed_key: str) -> int:
        for i, s in enumerate(self._get_seed_strings()):
            if s == seed_key:
                return i
        return -1

    def __repr__(self):
        return f"<List: {self.key} ({self.name!r})>"

    def _get_seed_strings(self) -> list[SeedSubjectString | ThingKey]:
        return [seed.key for seed in self.get_seeds()]

    @cached_property
    def last_update(self):
        last_updates = [seed.last_update for seed in self.get_seeds()]
        last_updates = [x for x in last_updates if x]
        if last_updates:
            return max(last_updates)
        else:
            return None

    @property
    def seed_count(self):
        return len(self.seeds)

    def get_editions(self) -> Iterable[Edition]:
        """Returns the editions objects belonging to this list."""
        for seed in self.get_seeds():
            if isinstance(seed.document, Thing) and seed.document.type.key == "/type/edition":
                yield cast(Edition, seed.document)

    def get_export_list(self) -> dict[str, list[dict]]:
        """Returns all the editions, works and authors of this list in arbitrary order.

        The return value is an iterator over all the entries. Each entry is a dictionary.

        This works even for lists with too many seeds as it doesn't try to
        return entries in the order of last-modified.
        """
        # Make one db call to fetch fully loaded Thing instances. By
        # default they are 'shell' instances that dynamically get fetched
        # as you access their attributes.
        things = cast(
            list[Thing],
            site.get().get_many([seed.key for seed in self.get_seeds() if seed._type != "subject"]),
        )

        # Create the return dictionary
        return {
            "editions": [thing.dict() for thing in things if isinstance(thing, Edition)],
            "works": [thing.dict() for thing in things if isinstance(thing, Work)],
            "authors": [thing.dict() for thing in things if isinstance(thing, Author)],
        }

    def _preload(self, keys):
        keys = list(set(keys))
        return self._site.get_many(keys)

    def preload_works(self, editions):
        return self._preload(w.key for e in editions for w in e.get("works", []))

    def preload_authors(self, editions):
        works = self.preload_works(editions)
        return self._preload(a.author.key for w in works for a in w.get("authors", []) if "author" in a)

    def load_changesets(self, editions):
        """Adds "recent_changeset" to each edition.

        The recent_changeset will be of the form:
            {
                "id": "...",
                "author": {
                    "key": "..",
                    "displayname", "..."
                },
                "timestamp": "...",
                "ip": "...",
                "comment": "..."
            }
        """
        for e in editions:
            if "recent_changeset" not in e:
                with contextlib.suppress(IndexError):
                    e["recent_changeset"] = self._site.recentchanges({"key": e.key, "limit": 1})[0]

    def _get_solr_query_for_subjects(self):
        terms = [seed.get_solr_query_term() for seed in self.get_seeds()]
        return " OR ".join(t for t in terms if t)

    def _get_all_subjects(self):
        q = self._get_solr_query_for_subjects()

        # Solr has a maxBooleanClauses constraint there too many seeds, the
        if len(self.seeds) > 500:
            logger.warning("More than 500 seeds. skipping solr query for finding subjects.")
            return []

        facet_names = ["subject_facet", "place_facet", "person_facet", "time_facet"]
        try:
            result = get_solr().select(q, fields=[], facets=facet_names, facet_limit=20, facet_mincount=1, request_label="LIST_SUBJECT_FACETS")
        except OSError:
            logger.error("Error in finding subjects of list %s", self.key, exc_info=True)
            return []

        def get_subject_prefix(facet_name):
            name = facet_name.replace("_facet", "")
            if name == "subject":
                return ""
            else:
                return name + ":"

        def process_subject(facet_name, title, count):
            prefix = get_subject_prefix(facet_name)
            key = prefix + title.lower().replace(" ", "_")
            url = "/subjects/" + key
            return web.storage({"title": title, "name": title, "count": count, "key": key, "url": url})

        def process_all():
            facets = result["facets"]
            for k in facet_names:
                for f in facets.get(k, []):
                    yield process_subject(f.name, f.value, f.count)

        return sorted(process_all(), reverse=True, key=lambda s: s["count"])

    def get_subjects(self, limit=20):
        def get_subject_type(s):
            if s.url.startswith("/subjects/place:"):
                return "places"
            elif s.url.startswith("/subjects/person:"):
                return "people"
            elif s.url.startswith("/subjects/time:"):
                return "times"
            else:
                return "subjects"

        d = web.storage(subjects=[], places=[], people=[], times=[])

        for s in self._get_all_subjects():
            kind = get_subject_type(s)
            if len(d[kind]) < limit:
                d[kind].append(s)
        return d

    def get_seeds(self, sort=False, resolve_redirects=False) -> list[Seed]:
        seeds: list[Seed] = []
        for s in self.seeds:
            seed = Seed.from_db(self, s)
            max_checks = 10
            while resolve_redirects and seed.type == "redirect" and max_checks:
                resolved_document = site.get().get(seed.document.location)
                seed = seed.copy_with(thing=resolved_document)
                max_checks -= 1
            seeds.append(seed)

        if sort:
            seeds = h.safesort(seeds, reverse=True, key=lambda seed: seed.last_update)

        return seeds

    def has_seed(self, seed: ThingReferenceDict | SeedSubjectString) -> bool:
        if isinstance(seed, dict):
            seed = seed["key"]
        return seed in self._get_seed_strings()

    # Expires after 60 seconds rather than being cleared on edit. Not a ("d" + key, ...) tuple key: those share one entry,
    # and so one expiry, with the page's history and lists, which use models.DATA_ENTRY_EXPIRES.
    @cache.memoize(key=lambda self: "default-cover-id" + self.key, expires=60)
    def _get_default_cover_id(self):
        for s in self.get_seeds():
            cover = s.get_cover()
            if cover:
                return cover.id

    def get_default_cover(self):
        cover_id = self._get_default_cover_id()
        return Image(self._site, "b", cover_id)

        # These functions cache and retrieve the 'my lists' section for mybooks.

    @cache.memoize(
        key=lambda self: patron_showcase_cache_key(self.key),
        expires=PATRON_SHOWCASE_TTL,
    )
    def get_patron_showcase(self, limit=3):
        return self._get_uncached_patron_showcase(limit=limit)

    def _get_uncached_patron_showcase(self, limit=3):
        title = self.name or "Unnamed List"
        n_covers = []
        seeds = self.get_seeds()
        for seed in seeds[:limit]:
            if cover := seed.get_cover():
                n_covers.append(cover.url("s"))
            else:
                n_covers.append(False)

        return {
            "title": title,
            "count": self.seed_count,
            "covers": n_covers,
        }


async def get_work_keys_async(list_key: str, offset: int, limit: int) -> list[ThingKey]:
    """The keys of the works on a list, and of the works of its editions, in list order from ``offset``: at most
    ``limit``, maybe with duplicates. Empty if ``list_key`` isn't a list."""
    lst = await infobase_async.get(list_key)
    if not lst or lst["type"]["key"] != "/type/list":
        return []
    seed_keys = [(seed.get("key") or seed["thing"]["key"]) if isinstance(seed, dict) else seed for seed in lst.get("seeds", [])]
    book_keys = [key for key in seed_keys if key.startswith(("/books/", "/works/"))][offset : offset + limit]
    editions = await infobase_async.get_many(key for key in book_keys if key.startswith("/books/"))
    return [(editions.get(key, {}).get("works") or [{"key": key}])[0]["key"] for key in book_keys]


class Seed:
    """Seed of a list.

    Attributes:
        * last_update
        * type - "edition", "work" or "subject"
        * document - reference to the edition/work document
        * title
        * url
        * cover
    """

    key: ThingKey | SeedSubjectString

    value: Thing | SeedSubjectString

    notes: str | None = None

    position: str | None = None
    """
    Position of the seed in a series list.
    E.g. '1', '2', '1-7', etc.
    """

    def __init__(
        self,
        list: List,
        value: Thing | SeedSubjectString | AnnotatedSeed,
    ):
        self._list = list
        self._type = None

        if isinstance(value, str):
            self.key = value
            self.value = value
            self._type = "subject"
        elif isinstance(value, dict):
            # AnnotatedSeed
            self.key = value["thing"].key
            self.value = value["thing"]
            self.notes = value.get("notes")
            self.position = value.get("position")
        else:
            self.key = value.key
            self.value = value

    @staticmethod
    def from_db(list: List, seed: Thing | SeedSubjectString) -> Seed:
        if isinstance(seed, str):
            return Seed(list, seed)
        # If there is a cache miss, `seed` is a client.Thing.
        # See https://github.com/internetarchive/openlibrary/issues/8882#issuecomment-1983844076
        elif isinstance(seed, Thing | client.Thing):
            if seed.key is None:
                return Seed(list, cast(AnnotatedSeed, seed._data))
            else:
                return Seed(list, seed)
        else:
            raise ValueError(f"Invalid seed: {seed!r}")

    @staticmethod
    def from_json(
        list: List,
        seed_json: SeedSubjectString | ThingReferenceDict | AnnotatedSeedDict,
    ):
        if isinstance(seed_json, dict):
            if "thing" in seed_json:
                seed_dict = cast(AnnotatedSeedDict, seed_json)  # Appease mypy

                # Validate that the key is not empty
                key = seed_dict["thing"]["key"]
                if not key or not key.strip():
                    raise ValueError("Seed key cannot be empty")

                annotated_seed = cast(
                    AnnotatedSeed,
                    {
                        "thing": Thing(list._site, key),
                    },
                )
                update_list_seed_metadata(annotated_seed, seed_dict)
                return Seed(list, annotated_seed)
            elif "key" in seed_json:
                thing_ref = cast(ThingReferenceDict, seed_json)  # Appease mypy

                # Validate that the key is not empty
                key = thing_ref["key"]
                if not key or not key.strip():
                    raise ValueError("Seed key cannot be empty")

                return Seed(list, Thing(list._site, key))
        return Seed(list, seed_json)

    def to_db(self) -> Thing | SeedSubjectString:
        """
        Returns a db-compatible (I.e. Thing) representation of the seed.
        """
        if isinstance(self.value, str):
            return self.value
        if self.has_metadata():
            return Thing(self._list._site, None, self.to_annotated_seed())
        else:
            return self.value

    def to_json(self) -> SeedSubjectString | ThingReferenceDict | AnnotatedSeedDict:
        if isinstance(self.value, str):
            return self.value
        elif self.has_metadata():
            return self.to_annotated_seed_dict()
        else:
            return {"key": self.key}

    def copy_with(self, thing: Thing | SeedSubjectString) -> Seed:
        new_seed = cast(AnnotatedSeed, self.to_annotated_seed() | {"thing": thing})
        return Seed(self._list, new_seed)

    def to_annotated_seed(self) -> AnnotatedSeed:
        d = cast(AnnotatedSeed, {"thing": self.value})
        update_list_seed_metadata(d, self.to_list_seed_metadata())
        return d

    def to_annotated_seed_dict(self) -> AnnotatedSeedDict:
        d: AnnotatedSeedDict = {"thing": {"key": self.key}}
        update_list_seed_metadata(d, self.to_list_seed_metadata())
        return d

    def to_list_seed_metadata(self) -> ListSeedMetadata:
        d: ListSeedMetadata = {}
        if self.notes:
            d["notes"] = self.notes
        if self.position:
            d["position"] = self.position
        return d

    def has_metadata(self) -> bool:
        return does_seed_have_metadata(self.to_annotated_seed())

    @cached_property
    def document(self) -> Subject | Thing:
        if isinstance(self.value, str):
            return get_subject(self.get_subject_url(self.value), request_label="LIST_SEED_SUBJECT")
        else:
            return self.value

    def get_solr_query_term(self):
        if self.type == "subject":
            typ, value = self.key.split(":", 1)
            # escaping value as it can have special chars like : etc.
            value = Solr.escape(value)
            return f"{typ}_key:{value}"
        else:
            doc_basekey = self.document.key.split("/")[-1]
            if self.type == "edition":
                return f"edition_key:{doc_basekey}"
            elif self.type == "work":
                return f"key:/works/{doc_basekey}"
            elif self.type == "author":
                return f"author_key:{doc_basekey}"
            else:
                logger.warning(
                    f"Cannot get solr query term for seed type {self.type}",
                    extra={"list": self._list.key, "seed": self.key},
                )
                return None

    @cached_property
    def type(self) -> str:
        if self._type:
            return self._type
        key = self.document.type.key
        if key in ("/type/author", "/type/edition", "/type/redirect", "/type/work"):
            return key.split("/")[-1]
        return "unknown"

    @property
    def title(self) -> str:
        if self.type in ("work", "edition"):
            return self.document.title or self.key
        elif self.type == "author":
            return self.document.name or self.key
        elif self.type == "subject":
            return self.key.replace("_", " ")
        else:
            return self.key

    @property
    def url(self):
        if self.document:
            return self.document.url()
        elif self.key.startswith("subject:"):
            return "/subjects/" + self.key.removeprefix("subject:")
        else:
            return "/subjects/" + self.key

    def get_subject_url(self, subject: SeedSubjectString) -> str:
        if subject.startswith("subject:"):
            return "/subjects/" + subject.removeprefix("subject:")
        else:
            return "/subjects/" + subject

    def get_cover(self):
        if self.type == "work":
            doc = cast(Work, self.document)
            return doc.get_cover(use_solr=False)
        elif self.type == "edition":
            doc = cast(Edition, self.document)
            return doc.get_cover()
        elif self.type == "author":
            doc = cast(Author, self.document)
            return doc.get_photo()
        elif self.type == "subject":
            doc = cast(Subject, self.document)
            return doc.get_default_cover()
        else:
            return None

    @cached_property
    def last_update(self):
        return self.document.get("last_modified")

    def dict(self):
        if self.type == "subject":
            url = self.url
            full_url = self.url
        else:
            url = self.key
            full_url = self.url

        d = {
            "url": url,
            "full_url": full_url,
            "type": self.type,
            "title": self.title,
            "last_update": (self.last_update and self.last_update.isoformat()) or None,
        }
        if cover := self.get_cover():
            d["picture"] = {"url": cover.url("S")}
        return d

    def __repr__(self):
        return f"<seed: {self.type} {self.key}>"

    __str__ = __repr__


class ListChangeset(Changeset):
    def get_added_seed(self):
        added = self.data.get("add")
        if added and len(added) == 1:
            return self.get_seed(added[0])

    def get_removed_seed(self):
        removed = self.data.get("remove")
        if removed and len(removed) == 1:
            return self.get_seed(removed[0])

    def get_list(self) -> List:
        return self.get_changes()[0]

    def get_seed(self, seed):
        """Returns the seed object."""
        if isinstance(seed, dict):
            seed = self._site.get(seed["key"])
        return Seed.from_db(self.get_list(), seed)


class SeriesDict(ListDict):
    pass


def get_work_sort_key(
    tpl: tuple[Work, WorkSeriesEdgeDB],
) -> tuple[str, int, float, str]:
    work, edge = tpl
    return _position_sort_key(edge.get("position"), work.key)


def _position_sort_key(position: str | None, work_key: str) -> tuple[str, int, float, str]:
    pos_str = str(position or "").strip()

    with contextlib.suppress(ValueError):
        return ("A: Numeric", 1, float(pos_str), work_key)

    if match := re.fullmatch(r"(\d+)\s*-\s*(\d+)", pos_str):
        lower = int(match.group(1))
        upper = int(match.group(2))
        return ("C: Range", upper - lower, float(lower), work_key)

    return ("B: Non-numeric", 0, 0.0, work_key)


class Series(List):
    SEED_LIMIT = 100

    @cached_property
    @typing.override
    def seeds(  # type: ignore[override]
        self,
    ) -> list[Thing | SeedSubjectString | AnnotatedSeedThing]:
        return [seed.to_db() for seed in self.get_seeds()]

    @typing.override
    def get_seeds(self, sort=False, resolve_redirects=False) -> list[Seed]:
        # Need to query for a series' seeds
        work_keys = site.get().things(
            {
                "type": "/type/work",
                "series": {"series": {"key": self.key}},
                "limit": self.SEED_LIMIT,
            },
        )
        works = cast(list[Work], site.get().get_many(work_keys))
        series_edges = [(work, edge) for work in works if (edge := work.find_series_edge(self.key))]

        sorted_edges = sorted(series_edges, key=get_work_sort_key)

        seeds: list[Seed] = []
        for work, edge in sorted_edges:
            seed_json = cast(AnnotatedSeedDict, {"thing": {"key": work.key}})
            update_list_seed_metadata(seed_json, edge)
            seeds.append(Seed.from_json(self, seed_json))
        return seeds

    def as_fake_solr_record(self):
        return {
            "key": self.key,
            "name": self.name,
        }


def register_models():
    client.register_thing_class("/type/list", List)
    client.register_thing_class("/type/series", Series)
    client.register_changeset_class("lists", ListChangeset)
    client.register_changeset_class("series", ListChangeset)


def register_types():
    types.register_type(r"^(/people/[^/]+)?/lists/OL\d+L$", "/type/list")
    types.register_type(r"^/series/OL\d+L$", "/type/series")
