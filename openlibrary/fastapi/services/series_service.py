"""Finds series that already cover what someone is about to create: ones with a similar name, and ones their books are in."""

from __future__ import annotations

import re
from collections import Counter

from pydantic import BaseModel

from openlibrary.core.lists.model import Series, series_position_sort_key
from openlibrary.plugins.worksearch.search import get_solr

# Say "this is a series" without naming one, so "The Harry Potter Series" finds "Harry Potter".
GENERIC_WORDS = frozenset({"series", "saga", "trilogy", "duology", "quartet", "cycle", "book", "books", "novel", "novels", "collection"})
LEADING_ARTICLES = frozenset({"the", "a", "an"})
MAX_NAME_TOKENS = 8
MIN_NAME_LENGTH = 3
MAX_MATCHES = 5
# More than are returned: series with no books sort last, and only then is the list cut.
NAME_CANDIDATES = 10
PREVIEW_WORKS = 3
PREVIEW_AUTHORS = 2


class SeriesWork(BaseModel):
    key: str
    title: str
    position: str = ""
    cover_id: int | None = None


class SeriesMatch(BaseModel):
    key: str
    name: str
    work_count: int
    authors: list[str] = []
    """The most common authors of its books, most common first."""
    works: list[SeriesWork] = []
    """Its first few books, in series order."""
    matched_title: str | None = None
    """A book in it whose title holds the name asked about, when its own name didn't match."""
    shared: list[SeriesWork] = []
    """The books asked about that are in it."""


class SimilarSeries(BaseModel):
    by_name: list[SeriesMatch] = []
    by_works: list[SeriesMatch] = []


def name_tokens(name: str) -> list[str]:
    """The words of a series name that identify it, lowercased: no leading article and no generic words."""
    tokens = re.findall(r"[^\W_]+(?:['\u2019][^\W_]+)*", name.lower())
    if tokens and tokens[0] in LEADING_ARTICLES:
        tokens = tokens[1:]
    return [t for t in tokens if t not in GENERIC_WORDS][:MAX_NAME_TOKENS]


def _fuzzy(token: str) -> str:
    # Numbers and the shortest words are matched exactly: "1984" isn't "1985", and one edit turns "ice" into "ace".
    if not token.isalpha() or len(token) < 4:
        return token
    return f"{token}~{1 if len(token) < 8 else 2}"


def name_query(tokens: list[str]) -> str:
    """A Solr query for series named with every token, allowing typos and an unfinished last word."""
    *head, last = tokens
    clauses = [_fuzzy(t) for t in head] + [f"({last}* OR {_fuzzy(last)})"]
    return f"name:({' '.join(clauses)})"


def _olid(key: str) -> str:
    return key.rsplit("/", 1)[-1]


type WorkWithAuthors = tuple[SeriesWork, list[str]]


async def _series_works(series_olids: list[str]) -> dict[str, list[WorkWithAuthors]]:
    """Each series' books in series order, each with its authors' names."""
    if not series_olids:
        return {}
    result = await get_solr().select_async(
        f"series_key:({' OR '.join(series_olids)})",
        fields=["key", "title", "author_name", "cover_i", "series_key", "series_position"],
        fq="type:work",
        rows=len(series_olids) * Series.SEED_LIMIT,
        request_label="SERIES_SIMILAR",
    )
    by_series: dict[str, list[WorkWithAuthors]] = {olid: [] for olid in series_olids}
    for doc in result.docs:
        for olid, position in zip(doc.get("series_key", []), doc.get("series_position", [])):
            if olid in by_series:
                work = SeriesWork(key=doc["key"], title=doc.get("title") or "", position=position, cover_id=doc.get("cover_i"))
                by_series[olid].append((work, doc.get("author_name") or []))
    for works in by_series.values():
        works.sort(key=lambda pair: series_position_sort_key(pair[0].position, pair[0].key))
    return by_series


def _match(key: str, name: str, works: list[WorkWithAuthors], **extra) -> SeriesMatch:
    authors = Counter(author for _, names in works for author in names if author)
    return SeriesMatch(
        key=key,
        name=name,
        work_count=len(works),
        authors=[author for author, _ in authors.most_common(PREVIEW_AUTHORS)],
        works=[work for work, _ in works[:PREVIEW_WORKS]],
        **extra,
    )


async def series_named_like(name: str, exclude: str | None = None) -> list[SeriesMatch]:
    """Series whose name is close to `name`, then series holding a book titled with it."""
    tokens = name_tokens(name)
    if len("".join(tokens)) < MIN_NAME_LENGTH:
        return []
    solr = get_solr()
    named = await solr.select_async(
        name_query(tokens),
        fields=["key", "name"],
        fq="type:series",
        q_op="AND",
        rows=NAME_CANDIDATES,
        request_label="SERIES_SIMILAR",
    )
    candidates: dict[str, dict] = {_olid(doc["key"]): {"name": doc.get("name") or ""} for doc in named.docs}

    # One word is in too many titles to say anything: "fire" is not a name for Harry Potter.
    if len(tokens) > 1:
        phrase = " ".join(tokens)
        titled = await solr.select_async(
            f'title:"{phrase}" OR alternative_title:"{phrase}"',
            fields=["title", "series_key", "series_name"],
            fq=["type:work", "series_key:*"],
            rows=NAME_CANDIDATES,
            request_label="SERIES_SIMILAR",
        )
        for doc in titled.docs:
            for olid, series_name in zip(doc["series_key"], doc.get("series_name", [])):
                candidates.setdefault(olid, {"name": series_name, "matched_title": doc.get("title")})

    candidates.pop(exclude or "", None)
    works = await _series_works(list(candidates))
    matches = [_match(f"/series/{olid}", works=works[olid], **fields) for olid, fields in candidates.items()]
    matches.sort(key=lambda match: match.work_count == 0)
    return matches[:MAX_MATCHES]


async def series_holding(work_olids: list[str], exclude: str | None = None) -> list[SeriesMatch]:
    """Series that any of these works are already in, the ones holding the most of them first."""
    if not work_olids:
        return []
    result = await get_solr().select_async(
        "key:({})".format(" OR ".join(f'"/works/{olid}"' for olid in work_olids)),
        fields=["key", "series_key", "series_name"],
        rows=len(work_olids),
        request_label="SERIES_SIMILAR",
    )
    names: dict[str, str] = {}
    held: Counter[str] = Counter()
    for doc in result.docs:
        for olid, series_name in zip(doc.get("series_key", []), doc.get("series_name", [])):
            if olid != exclude:
                names[olid] = series_name
                held[olid] += 1
    top = [olid for olid, _ in held.most_common(MAX_MATCHES)]
    works = await _series_works(top)
    asked = {f"/works/{olid}" for olid in work_olids}
    return [_match(f"/series/{olid}", names[olid], works[olid], shared=[work for work, _ in works[olid] if work.key in asked]) for olid in top]
