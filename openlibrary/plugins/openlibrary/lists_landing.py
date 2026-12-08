"""What the /lists landing page shows, and how a list earns its place on it."""

import logging
import random
import re
from datetime import date
from typing import TYPE_CHECKING, TypedDict

from openlibrary.core import cache
from openlibrary.core import helpers as h
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream.utils import markdown_excerpt
from openlibrary.plugins.worksearch.code import run_solr_query
from openlibrary.plugins.worksearch.schemes.lists import ListSearchScheme
from openlibrary.utils import dateutil
from openlibrary.utils.request_context import site

if TYPE_CHECKING:
    from openlibrary.core.lists.model import List, Seed, SeedCounts
    from openlibrary.plugins.upstream.models import User

logger = logging.getLogger("openlibrary.lists")

# Hand-picked lists. FEATURED_PER_DAY of them are shown each day; a key that no longer resolves is skipped.
FEATURED_LIST_KEYS: tuple[str, ...] = (
    "/people/susan_taylor794/lists/OL340705L",  # Firsthand accounts from the American Civil War
    "/people/davidscotson/lists/OL235275L",  # TIME's 100 best mystery and thriller books
    "/people/mekBot/lists/OL104041L",  # Popular books
    "/people/kalimari4239/lists/OL221181L",  # Forsyth County contested books
    "/people/sionnac/lists/OL25152L",  # Most requested print-disabled ebooks for California
    "/people/biggst/lists/OL247646L",  # Nebula Award for Best Novel
    "/people/CrazyMaggie/lists/OL114946L",  # Every book Rory read on Gilmore Girls
    "/people/diannas/lists/OL197439L",  # Picture books featuring fathers
    "/people/cricketnoises/lists/OL154803L",  # The Norton Book of Women's Lives
    "/people/katzenjammerina/lists/OL139074L",  # English childhood favourites, circa 1980
    "/people/kyrose2842/lists/OL196939L",  # Mark Fisher's The Weird and the Eerie
    "/people/cathrinerose/lists/OL118103L",  # Oxford History of England
    "/people/creativelylearning/lists/OL281015L",  # Queer mystery books
    "/people/artisansguild/lists/OL137480L",  # Victorian woodworking instruction
    "/people/BibliotecaETSEM/lists/OL47583L",  # Gothic architecture
    "/people/cardinalmoon/lists/OL62115L",  # Acting (auto)biographies
    "/people/ArtsEd4All/lists/OL142415L",  # The Angel Island Project
    "/people/bill2penn/lists/OL7139L",  # Diatom ebooks
    "/people/laadams04/lists/OL118758L",  # European monarchy
    "/people/MohamedAdel/lists/OL31077L",  # Global Voices books
)

FEATURED_PER_DAY = 2
SHOWCASE_LIMIT = 32
SHOWCASE_MIN_ITEMS = 8
SHOWCASE_MAX_ITEMS = 100
MIN_BLURB_WORDS = 5
BLURB_LENGTH = 140
COVERS_PER_CARD = 3
YOUR_LISTS_LIMIT = 3

# How many lists to pull from Solr to end up with a page's worth after the gate. Solr
# has no description to filter on, so most of the narrowing happens on the documents.
CANDIDATE_POOL = 400
CANDIDATE_BATCH = 50

# A list edited today gets this much on top of its 0-1 shuffle; half as much after a year.
RECENCY_WEIGHT = 0.5
YEAR_MS = 365 * 24 * 60 * 60 * 1000

# Names people give lists they keep for themselves.
_PERSONAL_NAME = re.compile(
    r"\b(tbr|to[- ]read|want to read|wish ?list|reading list|currently reading|untitled|test"
    r"|my (books?|lists?|library|collection|favou?rites)"
    r"|books i (have|own|read|want|like|love))\b",
    re.IGNORECASE,
)
# A single token joined by punctuation ("bb.political.w", "point_horror") is a label, not a title.
_SLUG_NAME = re.compile(r"\S*[_.]\S*|[a-z0-9]+(-[a-z0-9]+)+")
# Spam lists point readers off-site; a list made for reading here rarely needs a web address.
_WEB_ADDRESS = re.compile(r"https?://|www\.|\b[a-z0-9-]+\.(com|net|org|info|biz|xyz|io|co)\b", re.IGNORECASE)


class CardCover(TypedDict):
    url: str
    title: str
    author: str  # names joined for display; may be empty
    href: str


class ListCard(TypedDict):
    """A list as a card or row draws it. JSON-safe, so a section of them can sit in memcache."""

    key: str
    name: str
    blurb: str  # from _blurb(); may be empty
    owner_key: str | None
    owner_name: str
    counts: SeedCounts
    covers: list[CardCover]


class UserListCard(ListCard):
    modified: str  # relative or localized date, as text
    edit_url: str


def is_showcase_candidate(name: str, blurb: str, item_count: int) -> bool:
    """Whether a list reads as made for other people: titled, described and a browsable size."""
    name = name.strip()
    if not SHOWCASE_MIN_ITEMS <= item_count <= SHOWCASE_MAX_ITEMS:
        return False
    if len(name) < 4 or _PERSONAL_NAME.search(name) or _SLUG_NAME.fullmatch(name):
        return False
    return bool(blurb)


def has_web_address(text: str) -> bool:
    return bool(_WEB_ADDRESS.search(text))


def _owner_blocked(lst: List) -> bool:
    """Whether the list's owner has been blocked, which is how spam accounts end up."""
    if not (owner := lst.get_owner()):
        return False
    account = owner.get_account()
    return bool(account and account.is_blocked())


def _blurb(lst: List) -> str:
    """The description as a line of plain text, or nothing when it is too short to say what the list is."""
    blurb = markdown_excerpt(lst.description, BLURB_LENGTH) if lst.description else ""
    return blurb if len(blurb.split()) >= MIN_BLURB_WORDS else ""


def _cover_seeds(lst: List) -> list[Seed]:
    """The books a card may draw: subject seeds cost a search each, and author photos aren't covers."""
    # Looking a few seeds past the number needed covers for books that have no cover.
    return [seed for seed in lst.get_seeds()[: COVERS_PER_CARD * 2] if seed.type in ("work", "edition")]


def _covers(lst: List) -> list[CardCover]:
    """Books with covers first; books without one fill the rest, drawn as a blank cover with the title."""
    covers: list[CardCover] = []
    blanks: list[CardCover] = []
    for seed in _cover_seeds(lst):
        cover = seed.get_cover()
        # An edition lists its work's authors and then its own, which are often the same people.
        names = dict.fromkeys(author.name for author in seed.document.get_authors() if author.name)
        entry: CardCover = {"url": cover.url("M") if cover else "", "title": seed.title, "author": ", ".join(names), "href": seed.url}
        (covers if cover else blanks).append(entry)
        if len(covers) == COVERS_PER_CARD:
            break
    return (covers + blanks)[:COVERS_PER_CARD]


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
        "counts": lst.seed_counts,
        "covers": _covers(lst),
    }


def build_cards(lists: list[List]) -> list[ListCard]:
    if not lists:
        return []
    _preload(lists)
    return [build_card(lst) for lst in lists]


def build_user_cards(lists: list[List]) -> list[UserListCard]:
    """The rows of a reader's own lists page (lists/user_lists.html.jinja)."""
    return [
        {
            **card,
            "name": card["name"] or _("Untitled list"),
            # Any description helps here: the showcase's minimum length is for introducing a list to strangers.
            "blurb": markdown_excerpt(lst.description, BLURB_LENGTH) if lst.description else "",
            "modified": h.datestr(lst.last_modified),
            "edit_url": f"{lst.key}/edit",
        }
        for lst, card in zip(lists, build_cards(lists), strict=True)
    ]


def showcase_sort(day: date) -> str:
    """A Solr sort that shuffles lists once a day, weighted towards recently edited ones.

    Each list scores a random 0-1 plus RECENCY_WEIGHT / (1 + years since its last edit), so a
    list edited this week usually beats an old one, but an old one still turns up some days.
    """
    # random_* values run 0 to 2^31; dividing avoids scale(), which reads every document in the core.
    shuffle = f"div(field(random_{day:%Y%m%d}),2147483648)"
    recency = f"product({RECENCY_WEIGHT},recip(ms(NOW/DAY,last_modified),{1 / YEAR_MS:.3e},1,1))"
    return f"sum({shuffle},{recency}) desc"


def _gated_cards(limit: int, exclude: frozenset[str] = frozenset()) -> list[ListCard]:
    """The first `limit` lists in today's showcase order that pass the showcase gate, one per owner."""
    response = run_solr_query(
        ListSearchScheme(),
        {"q": "*:*"},
        rows=CANDIDATE_POOL,
        fields="key",
        facet=False,
        extra_params=[
            ("fq", f"seed_count:[{SHOWCASE_MIN_ITEMS} TO {SHOWCASE_MAX_ITEMS}]"),
            ("fq", "list_type:(user_list OR community_list)"),
            ("sort", showcase_sort(date.today())),
        ],
        request_label="LIST_HOME",
    )
    keys = [doc["key"] for doc in response.docs if doc["key"] not in exclude]
    chosen: list[List] = []
    owners: set[str] = set()
    # In batches, because a list document carries all its seeds and most pages fill early.
    for start in range(0, len(keys), CANDIDATE_BATCH):
        for lst in site.get().get_many(keys[start : start + CANDIDATE_BATCH]):
            owner_key = lst.key.rsplit("/lists/", 1)[0]
            # Ownerless (community) lists have an empty owner_key and aren't deduped against each other.
            if (owner_key and owner_key in owners) or not is_showcase_candidate(lst.name or "", _blurb(lst), len(lst.seeds)):
                continue
            if has_web_address(f"{lst.name} {lst.description or ''}"):
                continue
            # Last, because it costs a request per owner.
            if _owner_blocked(lst):
                continue
            if owner_key:
                owners.add(owner_key)
            chosen.append(lst)
            if len(chosen) == limit:
                break
        if len(chosen) == limit:
            break
    return build_cards(chosen)


def pick_featured[T](pool: list[T], day: date) -> list[T]:
    """The day's share of the featured pool: the same picks all day, different ones the next."""
    return random.Random(day.toordinal()).sample(pool, min(FEATURED_PER_DAY, len(pool)))


@cache.memoize("memcache", key="lists.home.featured.counts", expires=dateutil.HOUR_SECS)
def get_featured_cards() -> list[ListCard]:
    pool = [lst for lst in site.get().get_many(list(FEATURED_LIST_KEYS)) if lst.type.key == "/type/list"]
    return build_cards(pick_featured(pool, date.today()))


# The sort is seeded by the date, so the same lists stay up all day. The whole featured pool is
# excluded, not just today's picks, because the two sections are cached separately.
@cache.memoize("memcache", key="lists.home.showcase.counts", expires=dateutil.HOUR_SECS)
def get_showcase_cards(limit: int = SHOWCASE_LIMIT) -> list[ListCard]:
    return _gated_cards(limit, exclude=frozenset(FEATURED_LIST_KEYS))


def _section(loader, *args) -> list:
    # One section failing (Solr down, a broken list) leaves the rest of the page standing.
    try:
        return loader(*args)
    except Exception:
        logger.exception("Lists landing page: %s failed", loader.__name__)
        return []


def _your_lists(user: User) -> tuple[list[dict], int]:
    """The member's most recently changed lists, and how many they have (up to the 100 get_lists() returns)."""
    # Only the shown lists are fetched: a list document carries all its seeds, and personal lists have no size limit.
    keys = all_keys = user._get_lists_cached()
    if len(all_keys) > YOUR_LISTS_LIMIT:
        keys = site.get().things({"type": "/type/list", "key~": f"{user.key}/lists/*", "sort": "-last_modified", "limit": YOUR_LISTS_LIMIT})
    lists = sorted(site.get().get_many(keys), key=lambda lst: lst.last_modified, reverse=True)
    shown = [{"key": lst.key, "name": (lst.name or "").strip(), "item_count": len(lst.seeds)} for lst in lists]
    return shown, len(all_keys)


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
