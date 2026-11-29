"""Data models for the Weekly Prompt community feature (#14776, part of #12858).

A **prompt** is a staff-curated question ("What is Stephen King's best novel?").
A **submission** is a book a patron nominates in answer to it. Both live in the
Open Library database -- the ``weekly_prompt`` and ``prompt_submission`` tables
declared in :mod:`openlibrary.core.schema.sql` -- rather than in config or in
memory, so the homepage widget (#12859) reads real, time-stamped activity.

Storage is async psycopg3 through :mod:`openlibrary.core.async_db`, mirroring
:mod:`openlibrary.core.bestbook` and :mod:`openlibrary.core.yearly_reading_goals`;
each public method has a ``_sync`` bridge for the legacy web.py callers that are
not on an event loop.

Robust to work merges
=====================

A librarian can merge the work a submission nominated: its key becomes a
``/type/redirect`` pointing at the surviving work. A nomination stored against
the dead key would silently orphan -- the exact gap spelled out for ``likes`` in
:mod:`openlibrary.core.likes`.

This module closes that gap by **resolving on read**. The nominated ``work_key``
is stored as-nominated and never rewritten; :meth:`PromptSubmission.get_for_prompt`
walks each stored key through its redirect chain to the surviving key every time
it reads, reusing Open Library's existing resolver
(:meth:`openlibrary.core.models.Work.get_redirect_chain`). Resolving on read is
immediate -- a nomination survives a merge the instant the merge happens, with no
dependency on a background sweep ever running. (The sweep,
``Work.resolve_redirect_chain`` / ``resolve_redirects_bulk``, rewrites stored
keys for *other* features; wiring prompts into it as well is a possible
follow-up, but it is an optimisation, not what makes a read correct.)

Resolution is batched: :func:`resolve_work_keys` fetches every stored key in
one ``get_many`` and only a key that is actually a redirect pays for a
``get_redirect_chain`` walk, so the common (no-merge) case is a single Infobase
round trip rather than one per nomination. That round trip is still synchronous
on the calling thread; a high-traffic consumer should run the read off the event
loop (e.g. in an executor), which it can do without changing the stored data.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from openlibrary.core.async_db import class_row, fetch_all, fetch_one, fetch_val
from openlibrary.utils.async_utils import async_bridge

logger = logging.getLogger("openlibrary.weekly_prompt")


def resolve_work_keys(work_keys: list[str]) -> dict[str, str]:
    """Map each work key to its surviving key, in as few Infobase round trips as possible.

    One ``get_many`` fetches every key at once; a key that is not a redirect is
    already its own survivor (the overwhelming case absent a merge), so only a key
    that was actually merged pays for a :meth:`~openlibrary.core.models.Work.get_redirect_chain`
    walk. This reuses both ``get_many`` (the batch) and ``get_redirect_chain`` (the
    multi-hop walker) rather than reimplementing chain-following.

    Every key maps to something: its survivor, or -- when the chain cannot be
    resolved (no request context, an unknown/deleted key, a redirect cycle) -- the
    stored key itself, because a broken chain for one nomination must not fail the
    whole read. ``get_redirect_chain`` raises on a cycle rather than looping, so
    this always terminates.
    """
    # Imported lazily: openlibrary.core.models pulls in a large slice of the app,
    # and importing it at module load would make this lightweight data model
    # expensive to import (and risks an import cycle).
    from openlibrary.core.models import Work
    from openlibrary.utils.request_context import site

    unique = list(dict.fromkeys(work_keys))
    resolved = {key: key for key in unique}
    if not unique:
        return resolved
    try:
        things = site.get().get_many(unique)
    except Exception:  # noqa: BLE001 - no request context / Infobase error falls back to stored keys
        logger.warning("could not batch-resolve %d work keys; using stored keys", len(unique))
        return resolved
    by_key = {thing.key: thing for thing in things}
    for key in unique:
        thing = by_key.get(key)
        if thing is None:  # unknown or deleted key: the stored key is the best answer
            continue
        try:
            if thing.type.key == "/type/redirect" and (chain := Work.get_redirect_chain(key)):
                resolved[key] = chain[-1].key
        except Exception:  # noqa: BLE001 - a broken chain for one key keeps that stored key
            logger.warning("could not resolve redirect chain for %s; using stored key", key)
    return resolved


def resolve_work_key(work_key: str) -> str:
    """Resolve a single work key to its surviving key. See :func:`resolve_work_keys`."""
    return resolve_work_keys([work_key])[work_key]


@dataclass(frozen=True, slots=True)
class WeeklyPrompt:
    """A row from the ``weekly_prompt`` table."""

    id: int
    title: str
    description: str
    creator_username: str
    created: datetime | None

    TABLENAME = "weekly_prompt"

    @classmethod
    async def create(
        cls,
        title: str,
        creator_username: str,
        description: str = "",
        created: datetime | None = None,
    ) -> int:
        """Create a prompt and return its id.

        ``created`` defaults to the column default (UTC now). Pass a future
        ``created`` to schedule a prompt: it does not become the active prompt
        until that time has passed (see :meth:`get_active`).

        The ``created`` column is ``timestamp without time zone`` holding UTC, and
        :meth:`get_active` compares it against UTC, so a timezone-aware ``created``
        is normalised to naive UTC here. A naive value is taken to be UTC already
        (as the tests and callers pass it). Without this, a tz-aware value would
        be rotated into the DB session's timezone and a scheduled prompt could go
        live at the wrong moment.
        """
        if created is not None and created.tzinfo is not None:
            created = created.astimezone(UTC).replace(tzinfo=None)
        if created is None:
            row = await fetch_one(
                f"INSERT INTO {cls.TABLENAME} (title, description, creator_username) VALUES (%(title)s, %(description)s, %(creator_username)s) RETURNING id",
                {"title": title, "description": description, "creator_username": creator_username},
            )
        else:
            row = await fetch_one(
                f"INSERT INTO {cls.TABLENAME} (title, description, creator_username, created)"
                f" VALUES (%(title)s, %(description)s, %(creator_username)s, %(created)s) RETURNING id",
                {"title": title, "description": description, "creator_username": creator_username, "created": created},
            )
        assert row is not None  # a plain INSERT ... RETURNING always yields a row
        return row["id"]

    @classmethod
    def create_sync(
        cls,
        title: str,
        creator_username: str,
        description: str = "",
        created: datetime | None = None,
    ) -> int:
        return async_bridge.run(cls.create(title, creator_username, description, created))

    @classmethod
    async def get(cls, prompt_id: int) -> WeeklyPrompt | None:
        """One prompt by id, or None."""
        return await fetch_one(
            f"SELECT id, title, description, creator_username, created FROM {cls.TABLENAME} WHERE id = %(id)s",
            {"id": prompt_id},
            row_factory=class_row(cls),
        )

    @classmethod
    def get_sync(cls, prompt_id: int) -> WeeklyPrompt | None:
        return async_bridge.run(cls.get(prompt_id))

    @classmethod
    async def get_active(cls) -> WeeklyPrompt | None:
        """The current prompt: the most recent one whose ``created`` has passed.

        There is no "active" flag -- the newest prompt that has gone live wins,
        per the epic's current-prompt rule. A future-dated prompt is ignored
        until its time comes, which is what makes scheduling work.
        """
        return await fetch_one(
            f"SELECT id, title, description, creator_username, created FROM {cls.TABLENAME}"
            f" WHERE created <= (now() at time zone 'utc') ORDER BY created DESC, id DESC LIMIT 1",
            row_factory=class_row(cls),
        )

    @classmethod
    def get_active_sync(cls) -> WeeklyPrompt | None:
        return async_bridge.run(cls.get_active())


@dataclass(frozen=True, slots=True)
class PromptSubmission:
    """A row from the ``prompt_submission`` table.

    ``resolved_work_key`` is not a column: it is ``work_key`` walked through its
    redirect chain, populated by :meth:`get_for_prompt` on read. It is None on an
    object that has not been resolved (e.g. straight off :meth:`add`).
    """

    id: int
    prompt_id: int
    work_key: str
    edition_key: str | None
    submitter_username: str
    title: str | None
    cover_id: int | None
    ebook_access: str | None
    created: datetime | None
    resolved_work_key: str | None = None

    TABLENAME = "prompt_submission"

    @classmethod
    async def add(
        cls,
        prompt_id: int,
        work_key: str,
        submitter_username: str,
        edition_key: str | None = None,
        title: str | None = None,
        cover_id: int | None = None,
        ebook_access: str | None = None,
    ) -> int | None:
        """Nominate a book to a prompt. Returns the new row's id.

        A patron may nominate a given work to a given prompt only once; a repeat
        is a no-op (``ON CONFLICT DO NOTHING``) and returns None. ``work_key`` is
        stored exactly as nominated -- it is resolved on read, not on write, so a
        merge that happens *after* this nomination is still handled.
        """
        row = await fetch_one(
            f"""
            INSERT INTO {cls.TABLENAME}
                (prompt_id, work_key, edition_key, submitter_username, title, cover_id, ebook_access)
            VALUES
                (%(prompt_id)s, %(work_key)s, %(edition_key)s, %(submitter_username)s, %(title)s, %(cover_id)s, %(ebook_access)s)
            ON CONFLICT (prompt_id, work_key, submitter_username) DO NOTHING
            RETURNING id
            """,
            {
                "prompt_id": prompt_id,
                "work_key": work_key,
                "edition_key": edition_key,
                "submitter_username": submitter_username,
                "title": title,
                "cover_id": cover_id,
                "ebook_access": ebook_access,
            },
        )
        return row["id"] if row is not None else None

    @classmethod
    def add_sync(
        cls,
        prompt_id: int,
        work_key: str,
        submitter_username: str,
        edition_key: str | None = None,
        title: str | None = None,
        cover_id: int | None = None,
        ebook_access: str | None = None,
    ) -> int | None:
        return async_bridge.run(cls.add(prompt_id, work_key, submitter_username, edition_key, title, cover_id, ebook_access))

    @staticmethod
    def _dedupe_by_resolved(subs: list[PromptSubmission]) -> list[PromptSubmission]:
        """Collapse a patron's nominations that resolve to the same surviving work.

        The ``UNIQUE (prompt_id, work_key, submitter_username)`` constraint is on
        the *stored* key, so it cannot stop a patron nominating a work and then,
        after that work is merged, nominating the survivor under its new key --
        two stored rows that resolve to one book. Dedupe on
        ``(submitter_username, resolved_work_key)``, keeping the earliest (the
        list is ordered oldest-first), so the merge is invisible on read. Two
        *different* patrons nominating the same work are kept: the key is the
        pair, not the work alone.
        """
        seen: set[tuple[str, str | None]] = set()
        out: list[PromptSubmission] = []
        for s in subs:
            marker = (s.submitter_username, s.resolved_work_key)
            if marker in seen:
                continue
            seen.add(marker)
            out.append(s)
        return out

    @classmethod
    async def get_for_prompt(cls, prompt_id: int, resolve: bool = True) -> list[PromptSubmission]:
        """Every submission to a prompt, oldest first, each with its surviving key.

        With ``resolve`` (the default), ``resolved_work_key`` on each returned
        submission is ``work_key`` walked through its redirect chain -- so a
        nomination whose work was merged resolves to the survivor -- and a
        patron's nominations that now resolve to the same work are collapsed to
        one (see :meth:`_dedupe_by_resolved`). ``resolved_work_key`` is what a UI
        should render and link; ``work_key`` is the stored key to pass back to
        :meth:`remove`. With ``resolve=False`` the stored key is copied into
        ``resolved_work_key`` unchanged and no dedupe happens, skipping the
        Infobase lookups (useful where there is no request context, e.g. a
        pure-DB test).
        """
        rows = await fetch_all(
            f"SELECT id, prompt_id, work_key, edition_key, submitter_username, title, cover_id, ebook_access, created"
            f" FROM {cls.TABLENAME} WHERE prompt_id = %(prompt_id)s ORDER BY created ASC, id ASC",
            {"prompt_id": prompt_id},
            row_factory=class_row(cls),
        )
        if resolve:
            resolved = resolve_work_keys([s.work_key for s in rows])
            return cls._dedupe_by_resolved([replace(s, resolved_work_key=resolved[s.work_key]) for s in rows])
        return [replace(s, resolved_work_key=s.work_key) for s in rows]

    @classmethod
    def get_for_prompt_sync(cls, prompt_id: int, resolve: bool = True) -> list[PromptSubmission]:
        return async_bridge.run(cls.get_for_prompt(prompt_id, resolve))

    @classmethod
    async def get_count(cls, prompt_id: int) -> int:
        """Count of *stored* submission rows for a prompt.

        This is the raw row count, which is cheap but does not resolve redirects:
        across a work merge a patron's nomination and their re-nomination of the
        survivor count as two (see :meth:`_dedupe_by_resolved`). For a count that
        matches what a patron sees, take ``len(get_for_prompt(prompt_id))``, which
        is deduped. Kept as the cheap approximation for callers that only need an
        order-of-magnitude figure.
        """
        return (
            await fetch_val(
                f"SELECT count(*) FROM {cls.TABLENAME} WHERE prompt_id = %(prompt_id)s",
                {"prompt_id": prompt_id},
            )
            or 0
        )

    @classmethod
    def get_count_sync(cls, prompt_id: int) -> int:
        return async_bridge.run(cls.get_count(prompt_id))

    @classmethod
    async def remove(cls, prompt_id: int, work_key: str, submitter_username: str) -> int:
        """Withdraw a patron's own nomination. Returns the number removed (0 or 1).

        ``work_key`` is matched against the **stored** key, so pass
        ``PromptSubmission.work_key`` (which :meth:`get_for_prompt` returns beside
        ``resolved_work_key``), not the resolved/displayed key. After a merge the
        two differ, and passing the resolved key would match nothing and silently
        remove zero rows.
        """
        rows = await fetch_all(
            f"DELETE FROM {cls.TABLENAME}"
            f" WHERE prompt_id = %(prompt_id)s AND work_key = %(work_key)s AND submitter_username = %(submitter_username)s"
            f" RETURNING id",
            {"prompt_id": prompt_id, "work_key": work_key, "submitter_username": submitter_username},
        )
        return len(rows)

    @classmethod
    def remove_sync(cls, prompt_id: int, work_key: str, submitter_username: str) -> int:
        return async_bridge.run(cls.remove(prompt_id, work_key, submitter_username))
