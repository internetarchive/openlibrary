"""Tests for the `/feed` RSS feed of recent changes."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi import feed as feed_module
from openlibrary.fastapi.feed import router

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from fastapi import FastAPI


class FakePage:
    def __init__(self, data: Mapping[str, object], revision: int):
        self._data = data
        self.revision = revision

    def dict(self) -> Mapping[str, object]:
        return dict(self._data)


class FakeVersion:
    def __init__(
        self,
        key: str,
        revision: int,
        created: datetime,
        *,
        comment: str | None = "",
        author: object | None = None,
        ip: str = "127.0.0.1",
    ):
        self.key = key
        self.revision = revision
        self.created = created
        self.comment = comment
        self.author = author
        self.ip = ip


class FakeSite:
    def __init__(self, versions: list[FakeVersion], pages: dict[tuple[str, int], FakePage]):
        self._versions = versions
        self._pages = pages
        self.queries: list[dict] = []

    def versions(self, query: dict) -> list[FakeVersion]:
        self.queries.append(query)
        if "key" in query:
            return [change for change in self._versions if change.key == query["key"]]
        return list(self._versions)

    def get(self, key: str, revision: int | None = None, *, lazy: bool = False) -> FakePage | None:
        return self._pages.get((key, revision))

    def new(self, key: str, data: Mapping[str, object] | None = None) -> FakePage:
        return FakePage(data or {}, revision=0)


class FixedSite:
    def __init__(self, current_site: FakeSite):
        self._site = current_site

    def get(self) -> FakeSite:
        return self._site


@pytest.fixture
def app(site_page_app: Callable[..., FastAPI]) -> FastAPI:
    return site_page_app(router)


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> FakeSite:
    current_site = FakeSite(
        versions=[
            FakeVersion(
                "/books/OL1M",
                2,
                datetime(2026, 12, 28, 15, 4, 5),
                comment="Fixed & <checked>",
                author=SimpleNamespace(displayname="Ada Lovelace"),
            )
        ],
        pages={
            ("/books/OL1M", 1): FakePage({"title": "Old title"}, revision=1),
            ("/books/OL1M", 2): FakePage({"title": "New & Improved"}, revision=2),
        },
    )
    monkeypatch.setattr(feed_module, "site", FixedSite(current_site))
    return current_site


def test_returns_rss_feed(app: FastAPI, site: FakeSite):
    response = TestClient(app).get("/feed")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/rss+xml"
    root = ET.fromstring(response.text)
    assert root.tag == "rss"
    channel = root.find("channel")
    assert channel is not None
    assert channel.findtext("title") == "Infogami - Recent changes"
    assert channel.findtext("link") == "http://testserver"
    atom_link = channel.find("{http://www.w3.org/2005/Atom}link")
    assert atom_link is not None
    assert atom_link.get("href") == "http://testserver/feed"
    assert channel.findtext("lastBuildDate") == "Mon, 28 Dec 2026 15:04:05 GMT"
    item = channel.find("item")
    assert item is not None
    assert item.findtext("title") == "/books/OL1M"
    assert item.findtext("link") == "http://testserver/books/OL1M?m=diff&b=2"
    assert item.findtext("guid") == "http://testserver/books/OL1M?m=diff&b=2"
    assert item.findtext("pubDate") == "Mon, 28 Dec 2026 15:04:05 GMT"
    description = item.findtext("description") or ""
    assert "Path: /books/OL1M" in description
    assert "Comment: Fixed & <checked>" in description
    assert "Author: Ada Lovelace" in description
    assert '<table class="revisions' in description
    assert "Old title" in description
    assert "New &amp; Improved" in description


def test_key_query_filters_changes(app: FastAPI, site: FakeSite):
    site._versions.append(
        FakeVersion(
            "/authors/OL1A",
            1,
            datetime(2026, 12, 27, 12, 0, 0),
            author=SimpleNamespace(displayname="Grace Hopper"),
        )
    )

    response = TestClient(app).get("/feed", params={"key": "/books/OL1M"})

    assert response.status_code == 200
    assert site.queries[-1] == {"sort": "-created", "key": "/books/OL1M", "limit": 50, "offset": 0}
    items = ET.fromstring(response.text).findall("channel/item")
    assert [item.findtext("title") for item in items] == ["/books/OL1M"]


def test_first_revision_compares_with_an_empty_page(app: FastAPI, site: FakeSite):
    site._versions[:] = [
        FakeVersion(
            "/books/OL1M",
            1,
            datetime(2026, 12, 28, 15, 4, 5),
            comment=None,
            ip="172.16.0.1",
        )
    ]
    site._pages = {("/books/OL1M", 1): FakePage({"title": "First title"}, revision=1)}

    response = TestClient(app).get("/feed")

    assert response.status_code == 200
    description = ET.fromstring(response.text).findtext("channel/item/description") or ""
    assert "Author: 172.16.0.1" in description
    assert "Comment:" in description
    assert "First title" in description


def test_empty_feed_renders_without_changes(app: FastAPI, site: FakeSite):
    site._versions.clear()

    response = TestClient(app).get("/feed")

    assert response.status_code == 200
    root = ET.fromstring(response.text)
    assert root.findall("channel/item") == []
    assert root.findtext("channel/lastBuildDate") == ""


def test_head_returns_the_feed_headers(app: FastAPI, site: FakeSite):
    response = TestClient(app).head("/feed")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/rss+xml"
