from __future__ import annotations

from ..copydocs import KeyVersionPair, copy


class TestKeyVersionPair:
    def test_from_uri(self):
        pair = KeyVersionPair.from_uri("/works/OL1W?v=7")
        assert pair.key == "/works/OL1W"
        assert pair.version == "7"
        pair = KeyVersionPair.from_uri("/authors/OL1A")
        assert pair.key == "/authors/OL1A"
        assert pair.version is None

    def test_to_uri(self):
        make = KeyVersionPair._make

        assert make(["/authors/OL1A", None]).to_uri() == "/authors/OL1A"
        assert make(["/works/OL1W", "7"]).to_uri() == "/works/OL1W?v=7"


class FakeServer:
    """Mimics OpenLibrary's API class"""

    def __init__(self, docs: list[dict]):
        """
        :param list[dict] docs:
        """
        self.db: dict = {}  # Mapping of key to (Mp of revision to doc)
        self.search_queries: list[str] = []
        self.save_many(docs)

    def get(self, key: str, revision: int | None = None) -> dict | None:
        """
        :param str key:
        :param int or None revision:
        :return: dict or None
        """
        revisions = self.db.get(key, {})
        if revision is None and len(revisions) > 0:
            return max(list(revisions.values()), key=lambda d: d["revision"])
        else:
            return revisions.get(revision, None)

    def get_many(self, keys: list[str], max_length: int = 500) -> dict:
        """
        :param list of str keys:
        :return: Map of key to document
        """
        result = {}
        for k in keys:
            if k in self.db:
                result[k] = self.get(k)
        return result

    def search(self, query: str, limit: int = 10, offset: int = 0, fields: list[str] | None = None) -> dict:
        """Supports only the `key:("/works/OL1W" OR "/works/OL2W")` queries copy() makes for editions."""
        self.search_queries.append(query)
        work_keys = [key.strip('"') for key in query.removeprefix("key:(").removesuffix(")").split(" OR ")]
        editions = [doc for key in self.db if (doc := self.get(key)) and doc["type"]["key"] == "/type/edition"]
        docs = []
        for work_key in work_keys:
            if work_key in self.db:
                olids = [e["key"].removeprefix("/books/") for e in editions if {"key": work_key} in e.get("works", [])]
                # Like Solr, leave out edition_key for a work with no editions
                docs.append({"edition_key": olids} if olids else {})
        return {"docs": docs[:limit]}

    def save_many(self, docs: list[dict], comment: str | None = None) -> None:
        """
        :param list[dict] docs:
        :param str or None comment:
        """
        for doc in docs:
            key = doc["key"]
            revision = doc["revision"]
            if key not in self.db:
                self.db[key] = {}
            self.db[doc["key"]][revision] = doc


class TestCopy:
    def setup_method(self, method):
        self.docs = [
            {"key": "/works/OL1W", "revision": 1, "type": {"key": "/type/work"}},
            {"key": "/works/OL1W", "revision": 2, "type": {"key": "/type/work"}},
            {"key": "/works/OL1W", "revision": 3, "type": {"key": "/type/work"}},
            {"key": "/books/OL2M", "revision": 1, "type": {"key": "/type/edition"}},
        ]
        self.src = FakeServer(self.docs)
        self.dest = FakeServer([])

    def test_basic_copy(self):
        copy(self.src, self.dest, ["/books/OL2M"], "asdf")
        assert self.dest.get("/books/OL2M") == self.src.get("/books/OL2M")
        assert len(self.dest.db) == 1

    def test_default_get_gets_latest_version(self):
        copy(self.src, self.dest, ["/works/OL1W"], "asdf")
        assert self.dest.get("/works/OL1W") == self.src.get("/works/OL1W", 3)
        assert len(self.dest.db) == 1
        # Note revision would be 1 in the dest in actuality

    def test_getting_specific_version(self):
        copy(self.src, self.dest, ["/works/OL1W?v=1"], "asdf")
        assert self.dest.get("/works/OL1W") == self.src.get("/works/OL1W", 1)
        assert len(self.dest.db) == 1

    def test_editions_of_many_works_are_searched_in_batches(self):
        work_keys = [f"/works/OL{i}W" for i in range(1, 251)]
        docs = [{"key": key, "revision": 1, "type": {"key": "/type/work"}} for key in work_keys]
        docs += [{"key": f"/books/OL{i}M", "revision": 1, "type": {"key": "/type/edition"}, "works": [{"key": key}]} for i, key in enumerate(work_keys, start=1)]
        docs.append({"key": "/works/OL251W", "revision": 1, "type": {"key": "/type/work"}})
        src = FakeServer(docs)
        copy(src, self.dest, [*work_keys, "/works/OL251W"], "asdf", editions=True)
        assert [len(q.split(" OR ")) for q in src.search_queries] == [100, 100, 51]
        assert len(self.dest.db) == 501
