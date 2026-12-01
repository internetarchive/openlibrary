"""Tests for the edition merge engine (#14774).

The edition merge reuses the generic BasicMergeEngine / BasicRedirectEngine
infrastructure (the same engine author merges use) to redirect duplicate
editions onto a single master edition.
"""

import pytest
import web

from infogami.infobase import client, common
from openlibrary.plugins.upstream import merge_editions, models
from openlibrary.plugins.upstream.merge_editions import (
    EditionMergeEngine,
    EditionRedirectEngine,
)
from openlibrary.utils import dicthash
from openlibrary.utils.request_context import site


@pytest.fixture(autouse=True, scope="module")
def setup_models():
    # Configure test database settings before calling models.setup().
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(web.config, "db_parameters", {"dbn": "sqlite", "db": ":memory:"})
        models.setup()
        yield


class MockSite(client.Site):
    class Seq:
        def next_value(self, name):
            return 1

    def __init__(self):
        self.seq = self.Seq()
        self.store = {}
        self.docs = {}
        self.query_results = {}

    def get(self, key):
        doc = self.docs.get(key)
        if doc is None:
            return None
        data = self._process_dict(common.parse_query(doc))
        return client.create_thing(self, key, data)

    def things(self, query):
        return self.query_results.get(dicthash(query), [])

    def get_many(self, keys):
        return [self.get(k) for k in keys]

    def _get_backreferences(self, thing):
        return {}

    def save_many(self, docs, comment=None, data=None, action=None):
        self.add(docs)
        return [{"key": d["key"], "revision": 1} for d in docs]

    def add(self, docs):
        self.docs.update((doc["key"], doc) for doc in docs)


TYPE_EDITION = {"key": "/type/edition", "type": {"key": "/type/type"}}


class TestEditionMergeEngine:
    def setup_method(self, method):
        self.engine = EditionMergeEngine(EditionRedirectEngine())
        web.ctx.site = MockSite()
        site.set(web.ctx.site)

    def test_redirection(self):
        web.ctx.site.add(
            [
                TYPE_EDITION,
                {"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "Book", "works": [{"key": "/works/OL1W"}]},
                {"key": "/books/OL2M", "type": {"key": "/type/edition"}, "title": "Book", "works": [{"key": "/works/OL1W"}]},
            ]
        )

        self.engine.merge("/books/OL1M", ["/books/OL2M"])

        # The duplicate becomes a redirect to the master.
        assert web.ctx.site.get("/books/OL2M").dict() == {
            "key": "/books/OL2M",
            "type": {"key": "/type/redirect"},
            "location": "/books/OL1M",
        }
        # The master survives as an edition.
        assert web.ctx.site.get("/books/OL1M").type.key == "/type/edition"

    def test_master_keeps_its_work(self):
        # A duplicate attached to a different work must not pollute the master's works list.
        web.ctx.site.add(
            [
                TYPE_EDITION,
                {"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "Book", "works": [{"key": "/works/OL1W"}]},
                {"key": "/books/OL2M", "type": {"key": "/type/edition"}, "title": "Book", "works": [{"key": "/works/OL2W"}]},
            ]
        )

        self.engine.merge("/books/OL1M", ["/books/OL2M"])

        assert web.ctx.site.get("/books/OL1M").dict()["works"] == [{"key": "/works/OL1W"}]

    def test_identifiers_merged_into_master(self):
        web.ctx.site.add(
            [
                TYPE_EDITION,
                {"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "Book", "isbn_10": ["1111111111"]},
                {"key": "/books/OL2M", "type": {"key": "/type/edition"}, "title": "Book", "isbn_10": ["2222222222"]},
            ]
        )

        self.engine.merge("/books/OL1M", ["/books/OL2M"])

        assert set(web.ctx.site.get("/books/OL1M").dict()["isbn_10"]) == {"1111111111", "2222222222"}


class FakeUser(dict):
    def __init__(self, *, super_librarian=False, librarian=True, key="/people/tester"):
        super().__init__(key=key)
        self._super = super_librarian
        self._librarian = librarian

    def is_super_librarian_or_higher(self):
        return self._super

    def is_librarian(self):
        return self._librarian

    def is_librarian_or_higher(self):
        return self._librarian or self._super


class TestMergeEditionsPost:
    def setup_method(self, method):
        web.ctx.clear()
        web.ctx.site = MockSite()
        web.ctx.home = "http://0.0.0.0:8080"
        web.ctx.homepath = ""
        web.ctx.path = "/books/merge"
        web.ctx.realhome = web.ctx.home
        web.ctx.headers = []
        web.ctx.status = "200 OK"
        web.ctx.output = ""
        web.ctx.environ = {"HTTP_HOST": "0.0.0.0:8080", "SCRIPT_NAME": ""}
        site.set(web.ctx.site)
        web.ctx.site.add(
            [
                TYPE_EDITION,
                {"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "Book", "works": [{"key": "/works/OL1W"}]},
                {"key": "/books/OL2M", "type": {"key": "/type/edition"}, "title": "Book", "works": [{"key": "/works/OL1W"}]},
            ]
        )

    def _post(self, monkeypatch, user, form):
        monkeypatch.setattr(merge_editions, "get_current_user", lambda: user)
        monkeypatch.setattr(web, "input", lambda **kw: web.storage({**kw, **form}))
        return merge_editions.merge_editions()

    def test_super_librarian_post_does_not_mutate(self, monkeypatch):
        # The mutating merge moved to FastAPI POST /books/merge.json (driven by the
        # form's inline fetch). The web.py POST must NOT execute it — it re-renders.
        called = {}
        monkeypatch.setattr(merge_editions, "record_edition_merge", lambda *a, **k: called.setdefault("merged", True))
        monkeypatch.setattr(merge_editions, "render_template", lambda *a, **k: "FORM")
        page = self._post(
            monkeypatch,
            FakeUser(super_librarian=True),
            {"records": "OL1M,OL2M", "master": "OL1M", "merge_key": ["OL2M"], "mrid": None, "comment": None, "primary": None},
        )
        assert page.POST() == "FORM"
        assert "merged" not in called
        assert web.ctx.site.get("/books/OL2M").type.key == "/type/edition"

    def test_librarian_creates_pending_request(self, monkeypatch):
        calls = {}
        monkeypatch.setattr(
            merge_editions,
            "process_merge_request",
            lambda rtype, data: calls.setdefault("data", data) or {"id": 7},
        )
        page = self._post(
            monkeypatch,
            FakeUser(super_librarian=False, librarian=True),
            {"records": "OL1M,OL2M", "master": "OL1M", "merge_key": ["OL2M"], "mrid": None, "comment": None, "primary": None},
        )
        with pytest.raises(web.HTTPError):  # web.seeother to /merges
            page.POST()

        # A pending EDITION_MERGE request is created; nothing is redirected.
        assert calls["data"]["mr_type"] == 3
        assert calls["data"]["action"] == "create-pending"
        assert calls["data"]["olids"] == "OL1M,OL2M"
        assert web.ctx.site.get("/books/OL2M").type.key == "/type/edition"

    def test_non_librarian_forbidden(self, monkeypatch):
        page = self._post(
            monkeypatch,
            FakeUser(super_librarian=False, librarian=False),
            {"records": "OL1M,OL2M", "master": "OL1M", "merge_key": ["OL2M"], "mrid": None, "comment": None, "primary": None},
        )
        with pytest.raises(web.HTTPError):  # web.forbidden
            page.POST()
        assert web.ctx.site.get("/books/OL2M").type.key == "/type/edition"

    def test_empty_selection_merges_nothing(self, monkeypatch):
        # An empty merge_key must NOT fall back to "merge every other edition".
        called = {}
        monkeypatch.setattr(merge_editions, "record_edition_merge", lambda *a, **k: called.setdefault("merged", True))
        monkeypatch.setattr(merge_editions, "render_template", lambda *a, **k: "FORM")
        page = self._post(
            monkeypatch,
            FakeUser(super_librarian=True),
            {"records": "OL1M,OL2M", "master": "OL1M", "merge_key": [], "mrid": None, "comment": None, "primary": None},
        )
        # Re-renders the form rather than redirecting/merging.
        assert page.POST() == "FORM"
        assert "merged" not in called
        assert web.ctx.site.get("/books/OL2M").type.key == "/type/edition"

    def test_master_must_be_a_reviewed_edition(self, monkeypatch):
        # A master that is not one of the live reviewed editions re-renders, never merges.
        called = {}
        monkeypatch.setattr(merge_editions, "record_edition_merge", lambda *a, **k: called.setdefault("merged", True))
        monkeypatch.setattr(merge_editions, "render_template", lambda *a, **k: "FORM")
        page = self._post(
            monkeypatch,
            FakeUser(super_librarian=True),
            {"records": "OL1M,OL2M", "master": "OL9W", "merge_key": ["OL2M"], "mrid": None, "comment": None, "primary": None},
        )
        assert page.POST() == "FORM"
        assert "merged" not in called
        assert web.ctx.site.get("/books/OL2M").type.key == "/type/edition"

    def test_fastapi_merge_orchestration_produces_redirect(self, monkeypatch):
        # Exercise the FastAPI endpoint's orchestration helper end-to-end against a
        # real site (resolve -> engine -> save_many), asserting the actual redirect
        # outcome — the assurance the deleted web.py execute test used to give.
        import openlibrary.fastapi.merge_editions as fastapi_merge
        from openlibrary.fastapi.merge_editions import _merge

        monkeypatch.setattr(fastapi_merge, "get_current_user", lambda: FakeUser(super_librarian=True))
        _result, master_key, dupes = _merge("/books/OL1M", ["/books/OL2M"], "1.2.3.4")

        assert master_key == "/books/OL1M"
        assert dupes == ["/books/OL2M"]
        assert web.ctx.site.get("/books/OL2M").dict()["type"] == {"key": "/type/redirect"}
        assert web.ctx.site.get("/books/OL2M").dict()["location"] == "/books/OL1M"
        assert web.ctx.site.get("/books/OL1M").type.key == "/type/edition"

    def test_fastapi_merge_orchestration_filters_non_edition(self, monkeypatch):
        # A non-edition duplicate in the body is filtered by resolve_edition_merge
        # before the engine runs, so it is never redirected.
        import openlibrary.fastapi.merge_editions as fastapi_merge
        from openlibrary.fastapi.merge_editions import _merge

        monkeypatch.setattr(fastapi_merge, "get_current_user", lambda: FakeUser(super_librarian=True))
        web.ctx.site.add(
            [
                {"key": "/type/work", "type": {"key": "/type/type"}},
                {"key": "/works/OL9W", "type": {"key": "/type/work"}, "title": "A work"},
            ]
        )

        _result, _master_key, dupes = _merge("/books/OL1M", ["/books/OL2M", "/works/OL9W"], "1.2.3.4")

        assert dupes == ["/books/OL2M"]
        assert web.ctx.site.get("/books/OL2M").type.key == "/type/redirect"
        assert web.ctx.site.get("/works/OL9W").type.key == "/type/work"


class TestRecordEditionMerge:
    """record_edition_merge closes an existing request (mrid) or records a new MERGED one."""

    def setup_method(self, method):
        web.ctx.clear()
        web.ctx.site = MockSite()
        site.set(web.ctx.site)
        web.ctx.site.add(
            [
                TYPE_EDITION,
                {"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "Book"},
            ]
        )

    def test_closes_existing_request_by_mrid(self, monkeypatch):
        from openlibrary.core.edits import CommunityEditsQueue

        calls = {}
        monkeypatch.setattr(
            CommunityEditsQueue,
            "update_request_status_sync",
            classmethod(lambda cls, rid, status, reviewer, comment=None: calls.update(rid=rid, status=status, reviewer=reviewer, comment=comment) or 1),
        )
        monkeypatch.setattr(
            CommunityEditsQueue,
            "submit_request_sync",
            classmethod(lambda cls, *a, **k: calls.setdefault("submitted", True)),
        )

        merge_editions.record_edition_merge("tester", 42, ["OL1M", "OL2M"], "done")

        # The existing request is marked MERGED by this reviewer; no new row is submitted.
        assert calls == {"rid": 42, "status": CommunityEditsQueue.STATUS["MERGED"], "reviewer": "tester", "comment": "done"}

    def test_records_new_merged_request_when_no_mrid(self, monkeypatch):
        from openlibrary.core.edits import CommunityEditsQueue

        calls = {}
        monkeypatch.setattr(
            CommunityEditsQueue,
            "submit_request_sync",
            classmethod(lambda cls, url, submitter, **k: calls.update(url=url, submitter=submitter, **k)),
        )
        monkeypatch.setattr(
            CommunityEditsQueue,
            "update_request_status_sync",
            classmethod(lambda cls, *a, **k: calls.setdefault("updated", True)),
        )

        merge_editions.record_edition_merge("tester", None, ["OL1M", "OL2M"], "done")

        # A new MERGED EDITION_MERGE row is submitted with the race-safe unique_url guard.
        assert calls["url"] == "/books/merge?records=OL1M,OL2M&primary=OL1M"
        assert calls["submitter"] == "tester"
        assert calls["reviewer"] == "tester"
        assert calls["status"] == CommunityEditsQueue.STATUS["MERGED"]
        assert calls["mr_type"] == CommunityEditsQueue.TYPE["EDITION_MERGE"]
        assert calls["unique_url"] is True
        assert "updated" not in calls


class TestResolveEditionMerge:
    """resolve_edition_merge validates master + duplicates against live editions."""

    def setup_method(self, method):
        web.ctx.clear()
        web.ctx.site = MockSite()
        site.set(web.ctx.site)
        web.ctx.site.add(
            [
                TYPE_EDITION,
                {"key": "/type/redirect", "type": {"key": "/type/type"}},
                {"key": "/type/work", "type": {"key": "/type/type"}},
                {"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "Master"},
                {"key": "/books/OL2M", "type": {"key": "/type/edition"}, "title": "Dupe"},
                {"key": "/books/OL3R", "type": {"key": "/type/redirect"}, "location": "/books/OL1M"},
                {"key": "/works/OL9W", "type": {"key": "/type/work"}, "title": "A work"},
            ]
        )

    def test_valid(self):
        assert merge_editions.resolve_edition_merge("/books/OL1M", ["/books/OL2M"]) == ("/books/OL1M", ["/books/OL2M"])

    def test_master_excluded_from_duplicates(self):
        assert merge_editions.resolve_edition_merge("/books/OL1M", ["/books/OL1M", "/books/OL2M"]) == ("/books/OL1M", ["/books/OL2M"])

    def test_non_edition_duplicate_filtered_out(self):
        # A redirect or a work passed as a duplicate is dropped, not redirected.
        assert merge_editions.resolve_edition_merge("/books/OL1M", ["/books/OL2M", "/books/OL3R", "/works/OL9W"]) == ("/books/OL1M", ["/books/OL2M"])

    def test_master_not_an_edition_raises(self):
        with pytest.raises(ValueError, match="not an edition"):
            merge_editions.resolve_edition_merge("/works/OL9W", ["/books/OL2M"])

    def test_no_valid_duplicates_raises(self):
        with pytest.raises(ValueError, match="No valid duplicate editions"):
            merge_editions.resolve_edition_merge("/books/OL1M", ["/books/OL3R"])
