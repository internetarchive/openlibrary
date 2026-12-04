"""What the /import/feeds admin pages read and write: ``feed_registry`` rows, and
the import batch each feed harvests into."""

from __future__ import annotations

from typing import Any, Literal, get_args

import web
from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from openlibrary.bookworm.harvest import NON_OPDS_ADAPTERS, batch_name
from openlibrary.bookworm.registry import CURSOR_CLIENT, FEED_TYPE_OPDS, CursorStyle, FeedRegistry
from openlibrary.core.async_db import execute, fetch_all, fetch_one, fetch_val

FEED_TYPES = (FEED_TYPE_OPDS, *NON_OPDS_ADAPTERS)
ID_STRATEGIES = ("isbn", "gutenberg", "self_link", "standard_ebooks")
"""The ``id_strategy`` values :func:`openlibrary.bookworm.opds.extract_local_id` understands."""

FeedStatus = Literal["pending", "active"]


class FeedForm(BaseModel):
    """A feed as the create and edit forms post it.

    ``status``, ``id_strategy`` and ``cursor_style`` go into the ``data`` blob,
    merged over what is there, so config the form doesn't show survives an edit.
    """

    provider_name: str = Field(min_length=1)
    url: str = Field(min_length=1)
    feed_type: str = FEED_TYPE_OPDS
    status: FeedStatus = "pending"
    id_strategy: str = "isbn"
    cursor_style: CursorStyle = CURSOR_CLIENT

    @field_validator("provider_name", "url", mode="before")
    @classmethod
    def strip(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("feed_type")
    @classmethod
    def known_feed_type(cls, value: str) -> str:
        if value not in FEED_TYPES:
            raise ValueError(f"unknown feed_type: {value!r}")
        return value

    @field_validator("id_strategy")
    @classmethod
    def known_id_strategy(cls, value: str) -> str:
        if value not in ID_STRATEGIES:
            raise ValueError(f"unknown id_strategy: {value!r}")
        return value

    @classmethod
    def from_feed(cls, feed: FeedRegistry) -> FeedForm:
        # Built from a stored row, which may predate today's choices: no validation.
        return cls.model_construct(
            provider_name=feed.provider_name,
            url=feed.url,
            feed_type=feed.feed_type,
            status=feed.status,
            id_strategy=feed.id_strategy,
            cursor_style=feed.cursor_style,
        )

    def config(self) -> Jsonb:
        return Jsonb({"status": self.status, "id_strategy": self.id_strategy, "cursor_style": self.cursor_style})


STATUSES: tuple[str, ...] = get_args(FeedStatus)
CURSOR_STYLES: tuple[str, ...] = get_args(CursorStyle)


async def list_feeds() -> list[FeedRegistry]:
    rows = await fetch_all("SELECT * FROM feed_registry ORDER BY id")
    return [FeedRegistry._from_row(row) for row in rows]


async def get_feed(feed_id: int) -> FeedRegistry | None:
    row = await fetch_one("SELECT * FROM feed_registry WHERE id = %(id)s", {"id": feed_id})
    return FeedRegistry._from_row(row) if row else None


async def find_batches(feeds: list[FeedRegistry]) -> dict[int, web.storage]:
    """Each feed's import batch, keyed by feed id, with its items counted by status.

    A feed has no batch until its first harvest, so not every feed is in the result.
    """
    names = {batch_name(feed): feed.id for feed in feeds}
    if not names:
        return {}
    rows = await fetch_all(
        "SELECT b.id AS batch_id, b.name, i.status, count(i.id) AS count"
        " FROM import_batch b LEFT JOIN import_item i ON i.batch_id = b.id"
        " WHERE b.name = ANY(%(names)s)"
        " GROUP BY b.id, b.name, i.status ORDER BY b.id",
        {"names": list(names)},
    )
    batches: dict[int, web.storage] = {}
    for row in rows:
        feed_id = names[row["name"]]
        # import_batch.name isn't unique; harvesting uses the oldest batch of that name.
        batch = batches.setdefault(feed_id, web.storage(batch_id=row["batch_id"], name=row["name"], status_counts={}))
        if row["batch_id"] == batch.batch_id and row["status"] is not None:
            batch.status_counts[row["status"]] = row["count"]
    return batches


async def create_feed(form: FeedForm) -> int | None:
    """The new feed's id, or None if a feed with that provider and URL exists."""
    return await fetch_val(
        "INSERT INTO feed_registry (provider_name, url, feed_type, data)"
        " VALUES (%(provider_name)s, %(url)s, %(feed_type)s, %(data)s)"
        " ON CONFLICT (provider_name, url) DO NOTHING RETURNING id",
        _params(form),
    )


async def update_feed(feed_id: int, form: FeedForm) -> bool:
    """False if another feed already has that provider and URL."""
    try:
        await execute(
            "UPDATE feed_registry SET provider_name = %(provider_name)s, url = %(url)s, feed_type = %(feed_type)s,"
            " data = data || %(data)s, updated = (current_timestamp at time zone 'utc')"
            " WHERE id = %(id)s",
            {**_params(form), "id": feed_id},
        )
    except UniqueViolation:
        return False
    return True


async def delete_feed(feed_id: int) -> None:
    await execute("DELETE FROM feed_registry WHERE id = %(id)s", {"id": feed_id})


def _params(form: FeedForm) -> dict[str, Any]:
    return {"provider_name": form.provider_name, "url": form.url, "feed_type": form.feed_type, "data": form.config()}
