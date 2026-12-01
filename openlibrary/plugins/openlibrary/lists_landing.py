"""What the /lists landing page shows, and how a list earns its place on it."""

import logging
import re
from typing import TYPE_CHECKING, TypedDict

from openlibrary.core import cache
from openlibrary.plugins.upstream.utils import markdown_excerpt
from openlibrary.plugins.worksearch.code import run_solr_query
from openlibrary.plugins.worksearch.schemes.lists import ListSearchScheme
from openlibrary.utils import dateutil
from openlibrary.utils.request_context import site

if TYPE_CHECKING:
    from openlibrary.core.lists.model import List, Seed
    from openlibrary.plugins.upstream.models import User

logger = logging.getLogger("openlibrary.lists")

# Hand-picked lists, shown first and in this order. A key that no longer resolves is skipped.
FEATURED_LIST_KEYS: tuple[str, ...] = (
    "/people/susan_taylor794/lists/OL340705L",
    "/people/davidscotson/lists/OL235275L",
    "/people/mekBot/lists/OL104041L",
    "/people/smcvgped/lists/OL210986L",
    "/people/kalimari4239/lists/OL221181L",
    "/people/sionnac/lists/OL25152L",
)

SHOWCASE_MIN_ITEMS = 8
SHOWCASE_MAX_ITEMS = 100
MIN_BLURB_WORDS = 5
BLURB_LENGTH = 140
COVERS_PER_CARD = 3
YOUR_LISTS_LIMIT = 5

# How many lists to pull from Solr to end up with a page's worth after the gate. Solr
# has no description to filter on, so most of the narrowing happens on the documents.
CANDIDATE_POOL = 150

# Names people give lists they keep for themselves.
_PERSONAL_NAME = re.compile(
    r"\b(tbr|to[- ]read|want to read|wish ?list|reading list|currently reading|untitled|test"
    r"|my (books?|lists?|library|collection|favou?rites)"
    r"|books i (have|own|read|want|like|love))\b",
    re.IGNORECASE,
)
# A single token joined by punctuation ("bb.political.w", "point_horror") is a label, not a title.
_SLUG_NAME = re.compile(r"\S*[_.]\S*|[a-z0-9]+(-[a-z0-9]+)+")


class CardCover(TypedDict):
    url: str
    title: str
    author: str  # names joined for display; may be empty
    href: str


class ListCard(TypedDict):
    """A list as the landing page draws it. JSON-safe, so a section of them can sit in memcache."""

    key: str
    name: str
    blurb: str  # from _blurb(); may be empty
    owner_key: str | None
    owner_name: str
    item_count: int
    covers: list[CardCover]


def is_showcase_candidate(name: str, blurb: str, item_count: int) -> bool:
    """Whether a list reads as made for other people: titled, described and a browsable size."""
    name = name.strip()
    if not SHOWCASE_MIN_ITEMS <= item_count <= SHOWCASE_MAX_ITEMS:
        return False
    if len(name) < 4 or _PERSONAL_NAME.search(name) or _SLUG_NAME.fullmatch(name):
        return False
    return bool(blurb)


def _blurb(lst: List) -> str:
    """The description as a line of plain text, or nothing when it is too short to say what the list is."""
    blurb = markdown_excerpt(lst.description, BLURB_LENGTH) if lst.description else ""
    return blurb if len(blurb.split()) >= MIN_BLURB_WORDS else ""


def _cover_seeds(lst: List) -> list[Seed]:
    """The books a card may draw: subject seeds cost a search each, and author photos aren't covers."""
    # Looking a few seeds past the number needed covers for books that have no cover.
    return [seed for seed in lst.get_seeds()[: COVERS_PER_CARD * 2] if seed.type in ("work", "edition")]


def _covers(lst: List) -> list[CardCover]:
    covers: list[CardCover] = []
    for seed in _cover_seeds(lst):
        if cover := seed.get_cover():
            # An edition lists its work's authors and then its own, which are often the same people.
            names = dict.fromkeys(author.name for author in seed.document.get_authors() if author.name)
            covers.append({"url": cover.url("M"), "title": seed.title, "author": ", ".join(names), "href": seed.url})
            if len(covers) == COVERS_PER_CARD:
                break
    return covers


def _preload(lists: list[List]) -> None:
    """Fetches every document the cards of `lists` read in three requests, instead of one per book, author and owner."""
    keys = set()
    for lst in lists:
        if owner_key := lst.key.rsplit("/lists/", 1)[0]:
            keys.add(owner_key)
        keys.update(seed.key for seed in lst.get_seeds()[: COVERS_PER_CARD * 2] if seed.key.startswith("/"))
    site.get().get_many(list(keys))

    # An edition's authors are its own and its work's, so the works come before the authors.
    seeds = [seed for lst in lists for seed in _cover_seeds(lst)]
    editions = [seed.document for seed in seeds if seed.type == "edition"]
    works = [seed.document for seed in seeds if seed.type == "work"]
    works += site.get().get_many(list({work.key for edition in editions for work in edition.works or []}))
    author_keys = {a.author.key for work in works for a in work.authors or [] if a.author}
    author_keys.update(author.key for edition in editions for author in edition.authors or [])
    site.get().get_many(list(author_keys))


def build_card(lst: List) -> ListCard:
    owner = lst.get_owner()
    return {
        "key": lst.key,
        "name": (lst.name or "").strip(),
        "blurb": _blurb(lst),
        "owner_key": owner.key if owner else None,
        "owner_name": (owner.displayname or owner.key.split("/")[-1]) if owner else "",
        "item_count": len(lst.seeds),
        "covers": _covers(lst),
    }


def _gated_cards(sort: str, limit: int, exclude: frozenset[str] = frozenset()) -> list[ListCard]:
    """The first `limit` lists in `sort` order that pass the showcase gate, one per owner."""
    response = run_solr_query(
        ListSearchScheme(),
        {"q": "*:*"},
        rows=CANDIDATE_POOL,
        fields="key",
        sort=sort,
        facet=False,
        extra_params=[
            ("fq", f"seed_count:[{SHOWCASE_MIN_ITEMS} TO {SHOWCASE_MAX_ITEMS}]"),
            ("fq", "list_type:(user_list OR community_list)"),
        ],
        request_label="LIST_HOME",
    )
    keys = [doc["key"] for doc in response.docs if doc["key"] not in exclude]
    chosen: list[List] = []
    owners: set[str] = set()
    for lst in site.get().get_many(keys):
        owner_key = lst.key.rsplit("/lists/", 1)[0]
        if owner_key in owners or not is_showcase_candidate(lst.name or "", _blurb(lst), len(lst.seeds)):
            continue
        owners.add(owner_key)
        chosen.append(lst)
        if len(chosen) == limit:
            break
    _preload(chosen)
    return [build_card(lst) for lst in chosen]


@cache.memoize("memcache", key="lists.home.featured", expires=dateutil.HOUR_SECS)
def get_featured_cards() -> list[ListCard]:
    lists = [lst for lst in site.get().get_many(list(FEATURED_LIST_KEYS)) if lst.type.key == "/type/list"]
    _preload(lists)
    return [build_card(lst) for lst in lists]


# The sort is seeded by the date, so the same lists stay up all day.
@cache.memoize("memcache", key="lists.home.showcase", expires=dateutil.HOUR_SECS)
def get_showcase_cards(limit: int = 12) -> list[ListCard]:
    return _gated_cards("random.daily", limit, exclude=frozenset(FEATURED_LIST_KEYS))


def _section(loader, *args) -> list:
    # One section failing (Solr down, a broken list) leaves the rest of the page standing.
    try:
        return loader(*args)
    except Exception:
        logger.exception("Lists landing page: %s failed", loader.__name__)
        return []


def _your_lists(user: User) -> tuple[list[dict], int]:
    """The member's most recently changed lists, and how many they have (up to the 100 get_lists() returns)."""
    lists = user.get_lists()
    shown = [{"key": lst.key, "name": (lst.name or "").strip(), "item_count": len(lst.seeds)} for lst in lists[:YOUR_LISTS_LIMIT]]
    return shown, len(lists)


def landing_context(user: User | None) -> dict:
    """The arguments of lists/home.html.jinja."""
    your_lists, your_count = (_section(_your_lists, user) or ([], 0)) if user else ([], 0)
    return {
        "user_key": user.key if user else None,
        "your_lists": your_lists,
        "your_count": your_count,
        "featured": _section(get_featured_cards),
        "showcase": _section(get_showcase_cards),
    }
