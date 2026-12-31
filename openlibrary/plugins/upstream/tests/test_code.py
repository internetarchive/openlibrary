"""Tests for /works and /books lending preparation (issue #13419)."""

from datetime import datetime
from unittest.mock import Mock, patch

import pytest
import web

from infogami.utils import delegate, macro
from infogami.utils.app import modes
from openlibrary.core import db, lending
from openlibrary.plugins.upstream import code, recentchanges, utils


def make_edition(key, ocaid=None, availability=None, **extra):
    return web.storage(key=key, ocaid=ocaid, availability=availability or {}, **extra)


def make_work(key, editions, edition_count=None, **extra):
    work = web.storage(
        key=key,
        type=web.storage(key="/type/work"),
        works=[],
        edition_count=edition_count if edition_count is not None else len(editions),
        **extra,
    )
    work.get_sorted_editions = Mock(return_value=editions)
    return work


def make_direct_page(availability, ocaid="ia1", key="/books/OL1M"):
    """Edition page whose work lists that same edition."""
    edition = make_edition(key, ocaid=ocaid, availability=availability)
    work = make_work("/works/OL1W", [edition])
    edition.works = [work]
    return edition


def ia_provider():
    return Mock(short_name="ia")


def logged_in_user(*, loan=None, printdisabled=False):
    user = Mock()
    user.is_printdisabled.return_value = printdisabled
    user.get_loan_for.return_value = loan
    user.get_user_waiting_loans.return_value = None
    return user


class TestFillSlots:
    """Which pages offer their empty fields to fill in. The fields themselves are book_page.open_fields' to choose."""

    @pytest.fixture(autouse=True)
    def _stub_open_fields(self, monkeypatch):
        monkeypatch.setattr(code.book_page, "open_fields", lambda edition, site, user_key: ["publishers"])
        monkeypatch.setattr(code, "site", Mock())

    def _edition(self, key="/books/OL1M", fake=False):
        return make_edition(key, type=web.storage(key="/type/edition"), is_fake_record=lambda: fake)

    def test_a_member_on_an_edition_page_gets_its_empty_fields_named(self):
        edition = self._edition()
        assert code._fill_slots(edition, edition, {}, Mock(key="/people/me")) == {"publishers": "Fill in publisher"}

    def test_a_visitor_gets_none(self):
        edition = self._edition()
        assert code._fill_slots(edition, edition, {}, None) == {}

    def test_a_work_page_gets_none_for_the_edition_it_shows(self):
        work = make_work("/works/OL1W", [])
        assert code._fill_slots(work, self._edition(), {}, Mock(key="/people/me")) == {}

    def test_an_old_revision_and_a_record_made_from_a_scan_get_none(self):
        edition, scan = self._edition(), self._edition("/books/ia:foo", fake=True)
        assert code._fill_slots(edition, edition, {"v": "2"}, Mock(key="/people/me")) == {}
        assert code._fill_slots(scan, scan, {}, Mock(key="/people/me")) == {}


class TestPrepareBookPageEditionSelection:
    @pytest.fixture(autouse=True)
    def _stub_lending_state(self, monkeypatch):
        monkeypatch.setattr(lending, "get_lending_state", lambda *a, **kw: "locate")

    def test_direct_edition_page(self):
        ed2 = make_edition("/books/OL2M", ocaid="ia2", availability={"status": "open"})
        work = make_work("/works/OL1W", [ed2])
        page = ed2
        page.works = [work]

        context = code.prepare_book_page(page, {}, user=None)

        assert context.work is work
        assert context.edition is page
        assert context.editions == [ed2]

    def test_work_without_edition_uses_best_edition(self):
        ed1 = make_edition("/books/OL1M", ocaid="ia1", availability={"status": "open"})
        ed2 = make_edition("/books/OL2M", ocaid="ia2", availability={"status": "open"})
        work = make_work("/works/OL1W", [ed1, ed2])

        with patch("openlibrary.book_providers.get_best_edition", return_value=(ed2, None)) as mock_best:
            context = code.prepare_book_page(work, {}, user=None)

        mock_best.assert_called_once_with([ed1, ed2])
        assert context.work is work
        assert context.edition is ed2

    def test_explicit_edition_query_param(self):
        ed9 = make_edition("/books/OL9M", ocaid="ia9", availability={"status": "open"})
        work = make_work("/works/OL1W", [ed9])

        with patch.object(code.core.db, "get_type", return_value=ed9) as mock_get_type:
            context = code.prepare_book_page(work, {"edition": "key:/books/OL9M"}, user=None)

        mock_get_type.assert_called_once_with("/books/OL9M")
        assert context.edition is ed9

    def test_provider_id_edition_selection(self):
        ed1 = make_edition("/books/OL1M", ocaid="someid", availability={"status": "open"})
        ed2 = make_edition("/books/OL2M", ocaid="other", availability={"status": "open"})
        work = make_work("/works/OL1W", [ed1, ed2])

        mock_provider = Mock()
        mock_provider.get_olids.return_value = ["OL1M"]
        mock_provider.get_identifiers.side_effect = lambda e: [e.ocaid]

        with patch("openlibrary.book_providers.get_book_provider_by_name", return_value=mock_provider):
            context = code.prepare_book_page(work, {"edition": "ia:someid"}, user=None)

        assert context.edition is ed1

    def test_provider_id_with_extra_colons_does_not_crash(self):
        ed1 = make_edition("/books/OL1M", ocaid="someid", availability={"status": "open"})
        work = make_work("/works/OL1W", [ed1])

        mock_provider = Mock()
        mock_provider.get_olids.return_value = []
        mock_provider.get_identifiers.side_effect = lambda e: [e.ocaid]

        with patch("openlibrary.book_providers.get_book_provider_by_name", return_value=mock_provider):
            context = code.prepare_book_page(work, {"edition": "ia:someid:extra"}, user=None)

        # Splits on the first colon only, so a crafted multi-colon ?edition=
        # falls back to the best edition instead of raising ValueError.
        mock_provider.get_olids.assert_called_once_with("someid:extra")
        assert context.edition is ed1

    def test_orphan_edition_falls_back_to_synthetic_work(self):
        orphan_work = make_work("", [], edition_count=1)
        ed = make_edition("/books/OL1M", ocaid="ia1", availability={"status": "open"})
        ed.works = []
        ed.make_work_from_orphaned_edition = Mock(return_value=orphan_work)

        context = code.prepare_book_page(ed, {}, user=None)

        ed.make_work_from_orphaned_edition.assert_called_once()
        assert context.work is orphan_work
        assert context.show_observations is False
        assert context.edition is ed

    def test_merged_redirected_work(self):
        ed1 = make_edition("/books/OL1M", ocaid="ia1", availability={"status": "open"})
        redirect_work = web.storage(key="/works/OL1W", type=web.storage(key="/type/redirect"), location="/works/OL2W")
        real_work = make_work("/works/OL2W", [ed1])
        page = ed1
        page.works = [redirect_work]

        with patch.object(code, "get_document", return_value=real_work) as mock_get_document:
            context = code.prepare_book_page(page, {}, user=None)

        mock_get_document.assert_called_once_with("/works/OL1W")
        assert context.work is real_work
        assert context.work["title"] == "↪ /works/OL1W"


class TestPrepareBookPageAvailabilityFallback:
    @pytest.fixture(autouse=True)
    def _stub_lending_state(self, monkeypatch):
        monkeypatch.setattr(lending, "get_lending_state", lambda *a, **kw: "locate")

    def test_groundtruth_not_called_when_bulk_status_ok(self):
        page = make_direct_page({"status": "open", "is_readable": True})

        with patch.object(lending, "get_cached_groundtruth_availability") as mock_gt:
            context = code.prepare_book_page(page, {}, user=None)

        mock_gt.assert_not_called()
        assert context.edition.availability["status"] == "open"

    def test_groundtruth_called_only_for_selected_edition_on_bulk_error(self):
        ed_error = make_edition("/books/OL1M", ocaid="ia-error", availability={"status": "error"})
        ed_ok = make_edition("/books/OL2M", ocaid="ia-ok", availability={"status": "open"})
        work = make_work("/works/OL1W", [ed_error, ed_ok])
        page = ed_error
        page.works = [work]

        with patch.object(
            lending,
            "get_cached_groundtruth_availability",
            return_value={"status": "borrowable", "is_lendable": True, "available_to_borrow": True},
        ) as mock_gt:
            context = code.prepare_book_page(page, {}, user=None)

        mock_gt.assert_called_once_with("ia-error")
        assert context.edition is ed_error
        assert context.edition.availability["status"] == "borrowable"
        assert ed_ok.availability == {"status": "open"}

    def test_groundtruth_exception_degrades_instead_of_crashing_the_page(self):
        page = make_direct_page({"status": "error"})

        with patch.object(lending, "get_cached_groundtruth_availability", side_effect=TimeoutError("groundtruth timed out")) as mock_gt:
            context = code.prepare_book_page(page, {}, user=None)

        mock_gt.assert_called_once_with("ia1")
        assert context.edition.availability["status"] == "error"

    def test_groundtruth_fallback_runs_before_get_lending_state(self, monkeypatch):
        page = make_direct_page({"status": "error"})
        order = []

        def fake_gt(ocaid):
            order.append("gt")
            return {"status": "open", "is_readable": True}

        def fake_gls(doc, **kw):
            order.append("gls")
            assert doc.availability["status"] == "open"
            return "open"

        monkeypatch.setattr(lending, "get_cached_groundtruth_availability", fake_gt)
        monkeypatch.setattr(lending, "get_lending_state", fake_gls)

        context = code.prepare_book_page(page, {}, user=None)

        assert order == ["gt", "gls"]
        assert context.lending_state == "open"


class TestPrepareBookPageLendingState:
    """Uses real get_lending_state() so bulk -> groundtruth -> lending_state order is exercised."""

    def _run(self, page, *, gt=None, user=None, provider=None):
        with (
            patch.object(lending, "get_cached_groundtruth_availability", return_value=gt or {}) as mock_gt,
            patch("openlibrary.book_providers.get_book_provider", return_value=provider or ia_provider()),
            patch("openlibrary.accounts.get_current_user") as mock_get_user,
            patch.object(code, "_fill_slots", return_value={}),
        ):
            context = code.prepare_book_page(page, {}, user=user)
        return context, mock_gt, mock_get_user

    @pytest.mark.parametrize(
        ("gt_availability", "expected"),
        [
            ({"status": "open", "is_readable": True}, "open"),
            ({"status": "borrowable", "is_lendable": True, "available_to_borrow": True}, "borrowable"),
            ({"status": "waitlist", "is_lendable": True, "available_to_waitlist": True}, "waitlist"),
            ({"status": "private", "is_previewable": True}, "preview_only"),
            ({"status": "error"}, "locate"),
        ],
    )
    def test_lending_state_from_groundtruth_on_bulk_error(self, gt_availability, expected):
        context, mock_gt, mock_get_user = self._run(
            make_direct_page({"status": "error"}),
            gt=gt_availability,
            user=logged_in_user(),
        )
        mock_gt.assert_called_once_with("ia1")
        mock_get_user.assert_not_called()
        assert context.lending_state == expected

    def test_bulk_ok_skips_groundtruth_and_uses_bulk_state(self):
        page = make_direct_page({"status": "open", "is_readable": True})
        context, mock_gt, _ = self._run(page, user=logged_in_user())
        mock_gt.assert_not_called()
        assert context.lending_state == "open"

    def test_the_readers_own_loan_is_left_to_the_browser(self):
        """my-loan.js shows a held loan after the page renders, so the page never waits on archive.org for it."""
        page = make_direct_page({"status": "borrow_available", "is_lendable": True, "available_to_borrow": True})
        user = logged_in_user(loan={"expiry": "2030-01-01", "resource_type": "bookreader"})
        context, mock_gt, mock_get_user = self._run(page, user=user)
        mock_gt.assert_not_called()
        mock_get_user.assert_not_called()
        user.get_loan_for.assert_not_called()
        user.get_user_waiting_loans.assert_not_called()
        assert context.lending_state == "borrowable"

    def test_printdisabled_user_returns_printdisabled(self):
        context, mock_gt, mock_get_user = self._run(
            make_direct_page({"status": "error"}),
            gt={"status": "borrowable", "is_lendable": True, "available_to_borrow": True},
            user=logged_in_user(printdisabled=True),
        )
        mock_gt.assert_called_once_with("ia1")
        mock_get_user.assert_not_called()
        assert context.lending_state == "printdisabled"

    @pytest.mark.parametrize("user", [object(), None])
    def test_resolved_user_is_passed_to_get_lending_state(self, user):
        page = make_direct_page({"status": "open", "is_readable": True})
        with patch.object(lending, "get_lending_state", return_value="open") as mock_gls, patch.object(code, "_fill_slots", return_value={}):
            code.prepare_book_page(page, {}, user=user)
        mock_gls.assert_called_once()
        assert mock_gls.call_args.kwargs["user"] is user
        assert "check_loan_status" not in mock_gls.call_args.kwargs


class TestLoanStatusNoLongerDoesNetworkIO:
    def test_loan_status_template_invariants(self):
        with open("openlibrary/macros/LoanStatus.html") as f:
            source = f.read()
        assert "get_cached_groundtruth_availability" not in source
        assert "allow_expensive_availability_check" not in source

    def test_databar_work_template_has_no_expensive_check(self):
        with open("openlibrary/macros/databarWork.html") as f:
            source = f.read()
        assert "get_cached_groundtruth_availability" not in source
        assert "allow_expensive_availability_check" not in source
        assert "expensive_check" not in source

    def test_groundtruth_and_add_availability_are_not_template_globals(self):
        assert "get_cached_groundtruth_availability" not in web.template.Template.globals
        assert "add_availability" not in web.template.Template.globals
        assert callable(lending.get_cached_groundtruth_availability)


class TestViewModeRoutingIsolation:
    def test_html_view_uses_prepare_path(self):
        assert modes["view"][None] is code.view

    @pytest.mark.parametrize(
        ("mode", "encoding", "owner"),
        [
            ("edit", None, lambda: code.edit),
            ("history", None, lambda: recentchanges.history),
            ("revert", None, lambda: code.revert),
            ("diff", None, lambda: code.core.diff),
        ],
    )
    def test_other_html_modes_are_not_the_book_view(self, mode, encoding, owner):
        assert modes[mode][encoding] is owner()
        assert modes[mode][encoding] is not code.view

    def _mock_web_input(self, monkeypatch):
        monkeypatch.setattr(web, "input", lambda *a, **kw: web.storage(**kw))

    def test_non_book_work_path_skips_prepare(self, monkeypatch):
        self._mock_web_input(monkeypatch)
        with (
            patch.object(code.core.db, "get_version") as mock_get_version,
            patch.object(code.core.view, "GET", return_value="core-view-response") as mock_core_get,
        ):
            result = code.view().GET("/authors/OL1A")

        mock_get_version.assert_not_called()
        mock_core_get.assert_called_once()
        assert mock_core_get.call_args[0][1] == "/authors/OL1A"
        assert result == "core-view-response"

    @pytest.mark.parametrize(
        ("path", "type_key"),
        [
            ("/works/OL1W", "/type/work"),
            ("/books/OL1M", "/type/edition"),
        ],
    )
    def test_html_works_and_books_call_prepare_book_page(self, path, type_key, monkeypatch):
        self._mock_web_input(monkeypatch)
        page = web.storage(key=path, type=web.storage(key=type_key), works=[])
        fake_context = Mock(moved_to=None)
        fake_user = Mock(name="context.user")
        mock_render = Mock(return_value="rendered")
        monkeypatch.setattr(code.context, "user", fake_user, raising=False)
        with (
            patch.object(code.core.db, "get_version", return_value=page),
            patch.object(code, "prepare_book_page", return_value=fake_context) as mock_prepare,
        ):
            monkeypatch.setattr(code.render, "viewpage", mock_render, raising=False)
            code.view().GET(path)

        mock_prepare.assert_called_once()
        assert mock_prepare.call_args[0][0] is page
        assert mock_prepare.call_args[0][2] is fake_user
        mock_render.assert_called_once_with(page, fake_context)

    def test_json_view_never_calls_prepare_book_page(self, monkeypatch):
        from infogami.plugins.api import code as api_code

        monkeypatch.setattr(web, "input", lambda *a, **kw: web.storage(**kw))
        with (
            patch.object(code, "prepare_book_page") as mock_prepare,
            patch.object(api_code, "request", return_value='{"key": "/works/OL1W"}'),
        ):
            result = api_code.view().GET("/works/OL1W")

        mock_prepare.assert_not_called()
        assert result.rawtext == '{"key": "/works/OL1W"}'


class TestIntegratedBookPageRendering:
    """Real Templetor render of view.GET() -> prepare_book_page() -> viewpage -> edition view -> LoanStatus."""

    def _load_fake_request(self, path, site, monkeypatch):
        from openlibrary.plugins.upstream import models as upstream_models

        upstream_models.setup()

        app = web.application()
        app.load({"PATH_INFO": path, "REQUEST_METHOD": "GET", "HTTP_HOST": "openlibrary.org"})
        web.ctx.site = site
        web.ctx.lang = "en"

        monkeypatch.setattr("openlibrary.core.ia.get_api_response", lambda *a, **kw: {})
        if site.get("/config/edition") is None:
            site.quicksave("/config/edition", "/type/object", classifications=[], roles=[])

        monkeypatch.setattr(delegate, "create_site", lambda: site)
        delegate.initialize_context()
        macro.load_macros("openlibrary", lazy=True)
        web.template.Template.globals["request"] = utils.Request()

        class _ZeroRow(dict):
            def __missing__(self, key):
                return 0

        fake_db = Mock()
        fake_db.query = Mock(return_value=[_ZeroRow()])
        fake_db.select = Mock(return_value=[_ZeroRow()])
        monkeypatch.setattr(db, "get_db", lambda: fake_db)

        def fake_versions(q):
            return [web.storage(key=q.get("key"), revision=1, author=None, created=datetime.now())]

        monkeypatch.setattr(site, "versions", fake_versions)

        # Mock Ratings.get_rating_stats_sync to avoid async DB calls
        monkeypatch.setattr("openlibrary.core.ratings.Ratings.get_rating_stats_sync", lambda work_id: {"avg_rating": 4.0, "num_ratings": 10})
        # Mock bookshelf summaries too: this template test uses a fake sync DB,
        # while migrated bookshelf reads go through the async DB pool.
        monkeypatch.setattr("openlibrary.core.bookshelves.Bookshelves.get_num_users_by_bookshelf_by_work_id_sync", lambda work_id: {})

        # The real book template now reads observation metrics through the async pool.
        # Keep this rendering test independent of async database configuration.
        async def fake_fetch_observation_count(*args, **kwargs):
            return 0

        monkeypatch.setattr("openlibrary.core.observations.fetch_val", fake_fetch_observation_count)
        monkeypatch.setattr(upstream_models.Work, "_solr_data", {})

    def test_work_page_renders_open_lending_state_after_groundtruth_fallback(self, monkeypatch, mock_site, render_template, request_context_fixture):
        request_context_fixture(lang="en")
        mock_site.quicksave("/works/OL1W", "/type/work", title="Integration Test Work", edition_count=1)
        mock_site.quicksave(
            "/books/OL1M",
            "/type/edition",
            title="Integration Test Edition",
            works=[{"key": "/works/OL1W"}],
            ocaid="integrationtest001",
        )
        monkeypatch.setattr(lending, "get_availability", lambda *a, **kw: {})

        groundtruth_calls = []

        def fake_groundtruth(ocaid):
            groundtruth_calls.append(ocaid)
            return {"status": "open", "identifier": ocaid, "is_readable": True}

        monkeypatch.setattr(lending, "get_cached_groundtruth_availability", fake_groundtruth)

        lending_state_calls = []
        real_get_lending_state = lending.get_lending_state

        def spy_get_lending_state(*a, **kw):
            lending_state_calls.append((a, kw))
            return real_get_lending_state(*a, **kw)

        monkeypatch.setattr(lending, "get_lending_state", spy_get_lending_state)

        self._load_fake_request("/works/OL1W", mock_site, monkeypatch)
        monkeypatch.setattr(code.context, "user", None, raising=False)

        html = str(code.view().GET("/works/OL1W"))

        assert groundtruth_calls == ["integrationtest001"]
        assert len(lending_state_calls) == 1
        assert 'data-lending-state="open"' in html
        assert "waitinglist-form" not in html

    def test_edition_page_renders_via_real_templates(self, monkeypatch, mock_site, render_template, request_context_fixture):
        request_context_fixture(lang="en")
        mock_site.quicksave("/works/OL2W", "/type/work", title="Second Integration Work", edition_count=1)
        mock_site.quicksave(
            "/books/OL2M",
            "/type/edition",
            title="Second Integration Edition",
            works=[{"key": "/works/OL2W"}],
            ocaid="integrationtest002",
            isbn_10=["0143038257", "0-545-01022-5"],
            isbn_13=["9780306406157"],
        )
        monkeypatch.setattr(
            lending,
            "get_availability",
            lambda kind, ids: {i: {"status": "open", "identifier": i, "is_readable": True} for i in ids},
        )

        groundtruth_calls = []
        monkeypatch.setattr(
            lending,
            "get_cached_groundtruth_availability",
            lambda ocaid: groundtruth_calls.append(ocaid) or {},
        )

        self._load_fake_request("/books/OL2M", mock_site, monkeypatch)
        monkeypatch.setattr(code.context, "user", None, raising=False)

        html = str(code.view().GET("/books/OL2M"))

        assert groundtruth_calls == []
        assert 'data-lending-state="open"' in html
        assert 'data-isbns="0143038257 0-545-01022-5 9780306406157 ' in html
        assert 'id="editions-controls"' not in html

    @pytest.mark.parametrize(
        ("work_fields", "edition_fields", "expected_title", "expected_description"),
        [
            # Blurb wins, markdown flattened; author falls back to the edition's own
            (
                {"description": "A *desert* planet, and a boy."},
                {"publish_date": "1965", "authors": [{"key": "/authors/OL1A"}]},
                "Meta Edition (1965) by Frank Herbert",
                "A desert planet, and a boy.",
            ),
            # No blurb: when and by whom, plus a non-English language
            (
                {},
                {"publish_date": "May 1965", "publishers": ["Chilton"], "languages": [{"key": "/languages/spa"}]},
                "Meta Edition (1965)",
                "Edition published in 1965 by Chilton · Spanish",
            ),
            # English is left out; no year means no parens
            ({}, {"publishers": ["Chilton"], "languages": [{"key": "/languages/eng"}]}, "Meta Edition", "Edition published by Chilton"),
        ],
    )
    def test_share_title_and_description(
        self, monkeypatch, mock_site, render_template, request_context_fixture, work_fields, edition_fields, expected_title, expected_description
    ):
        from infogami.utils.context import context

        request_context_fixture(lang="en")
        mock_site.quicksave("/authors/OL1A", "/type/author", name="Frank Herbert")
        mock_site.quicksave("/languages/eng", "/type/language", name="English", code="eng")
        mock_site.quicksave("/languages/spa", "/type/language", name="Spanish", code="spa")
        mock_site.quicksave("/works/OL3W", "/type/work", title="Meta Work", edition_count=1, **work_fields)
        mock_site.quicksave("/books/OL3M", "/type/edition", title="Meta Edition", works=[{"key": "/works/OL3W"}], **edition_fields)
        monkeypatch.setattr(lending, "get_availability", lambda kind, ids: {})
        monkeypatch.setattr(lending, "get_cached_groundtruth_availability", lambda ocaid: {})

        self._load_fake_request("/books/OL3M", mock_site, monkeypatch)
        monkeypatch.setattr(code.context, "user", None, raising=False)

        page = code.view().GET("/books/OL3M")
        og = {m.attrs["property"]: m.attrs["content"] for m in context.metatags if "property" in m.attrs}

        assert page.title == expected_title
        assert og["og:title"] == f"{expected_title} | Open Library"
        assert context.description == og["og:description"] == expected_description


class TestMovedEditionRedirect:
    """/works/OL1W?edition=X when X is an edition of another work (issue #7381)."""

    @pytest.fixture(autouse=True)
    def _records(self, monkeypatch, mock_site):
        self.site = mock_site
        for key in ("/works/OL1W", "/works/OL2W", "/works/OL3W"):
            mock_site.quicksave(key, "/type/work", title="A Work", edition_count=1)
        mock_site.quicksave("/works/OL8W", "/type/redirect", location="/works/OL1W")
        mock_site.quicksave("/works/OL9W", "/type/redirect", location="/works/OL2W")
        mock_site.quicksave("/works/OL10W", "/type/delete")
        self._edition("/books/OL1M", ["/works/OL1W"], ocaid="here")

        monkeypatch.setattr("openlibrary.plugins.upstream.models.Work._solr_data", {})
        monkeypatch.setattr(lending, "get_availability", lambda *a, **kw: {})
        monkeypatch.setattr(lending, "get_cached_groundtruth_availability", lambda ocaid: {})
        monkeypatch.setattr(lending, "get_lending_state", lambda *a, **kw: "locate")
        monkeypatch.setattr(code.context, "user", None, raising=False)
        monkeypatch.setattr(code.render, "viewpage", lambda page, *a: ("rendered", page.key, *a), raising=False)

    def _edition(self, key, works, type="/type/edition", **data):
        self.site.quicksave(key, type, title="An Edition", works=[{"key": w} for w in works], **data)

    def _load(self, path, query):
        env = {"PATH_INFO": path, "QUERY_STRING": query, "REQUEST_METHOD": "GET", "HTTP_HOST": "openlibrary.org"}
        web.application().load(env)
        web.ctx.site = self.site

    def _get(self, path, query=""):
        """The Location the page redirects to, or None when it renders."""
        self._load(path, query)
        try:
            result = code.view().GET(path)
        except web.seeother:
            assert web.ctx.status == "303 See Other"
            return dict(web.ctx.headers)["Location"].removeprefix("http://openlibrary.org")
        assert result[:2] == ("rendered", path)
        assert isinstance(result[2], code.BookPageContext)
        return None

    @pytest.mark.parametrize(
        "query",
        [
            "edition=key:/books/OL2M",
            "edition=key%3A%2Fbooks%2FOL2M",
            "edition=ia:moved",
            "edition=ia%3Amoved",
            "edition=moved",
            "edition=gutenberg:1234",
            "mode=all&edition=ia%3Amoved&debug=true&q=a%26b",
        ],
    )
    def test_redirects_to_the_editions_work_with_the_same_query(self, query):
        self._edition("/books/OL2M", ["/works/OL2W"], ocaid="moved", identifiers={"project_gutenberg": ["1234"]})
        assert self._get("/works/OL1W", query) == f"/works/OL2W?{query}"
        assert self._get("/works/OL2W", query) is None

    def test_redirects_past_a_merged_work(self):
        self._edition("/books/OL2M", ["/works/OL9W"])
        assert self._get("/works/OL1W", "edition=key:/books/OL2M") == "/works/OL2W?edition=key:/books/OL2M"
        assert self._get("/works/OL2W", "edition=key:/books/OL2M") is None

    @pytest.mark.parametrize(
        ("works", "extra"),
        [
            pytest.param(["/works/OL1W"], {}, id="edition of this work"),
            pytest.param(["/works/OL2W", "/works/OL1W"], {}, id="edition of several works including this one"),
            pytest.param(["/works/OL8W"], {}, id="edition of a work merged into this one"),
            pytest.param(["/works/OL2W", "/works/OL8W"], {}, id="edition of several works, one merged into this one"),
            pytest.param([], {}, id="edition without a work"),
            pytest.param(["/works/OL10W"], {}, id="edition of a deleted work"),
            pytest.param(["/works/OL404W"], {}, id="edition of an unknown work"),
            pytest.param(["/works/OL2W"], {"type": "/type/delete"}, id="deleted edition"),
        ],
    )
    @pytest.mark.parametrize("edition", ["key:/books/OL2M", "ia:moved", "moved"])
    def test_renders_the_requested_page(self, works, extra, edition):
        self._edition("/books/OL2M", works, ocaid="moved", **extra)
        assert self._get("/works/OL1W", f"edition={edition}") is None

    @pytest.mark.parametrize("edition", ["key:/books/OL404M", "ia:unknown", "unknown", "nosuchprovider:1", "key:/works/OL2W", ""])
    def test_renders_when_no_edition_is_found(self, edition):
        assert self._get("/works/OL1W", f"edition={edition}") is None

    @pytest.mark.parametrize("edition", ["ia:shared", "shared"])
    def test_an_identifier_shared_with_an_edition_of_this_work_renders(self, edition):
        self._edition("/books/OL2M", ["/works/OL2W"], ocaid="shared", publish_date="2020")
        self._edition("/books/OL3M", ["/works/OL1W"], ocaid="shared", publish_date="1990")
        assert self._get("/works/OL1W", f"edition={edition}") is None

    def test_an_identifier_shared_only_by_other_works_redirects_once(self):
        self._edition("/books/OL2M", ["/works/OL2W"], ocaid="shared")
        self._edition("/books/OL3M", ["/works/OL3W"], ocaid="shared")
        assert self._get("/works/OL1W", "edition=ia:shared") == "/works/OL2W?edition=ia:shared"
        assert self._get("/works/OL2W", "edition=ia:shared") is None

    @pytest.mark.parametrize(
        ("path", "query"),
        [
            ("/books/OL1M", "edition=key:/books/OL2M"),
            ("/books/OL1M", "edition=ia:moved"),
            ("/works/OL1W", "v=1&edition=key:/books/OL2M"),
            ("/works/OL1W", "v=1&edition=ia:moved"),
        ],
    )
    def test_edition_pages_and_old_revisions_render(self, path, query):
        self._edition("/books/OL2M", ["/works/OL2W"], ocaid="moved")
        # ?v= reaches the site as a string; the mock files revisions under ints.
        self.site.docs_historical["/works/OL1W", "1"] = self.site.docs["/works/OL1W"]
        assert self._get(path, query) is None

    def test_a_merged_work_keeps_its_own_redirect(self):
        self._edition("/books/OL2M", ["/works/OL2W"])
        self._load("/works/OL8W", "edition=key:/books/OL2M")
        code.view().GET("/works/OL8W")
        assert web.ctx.status == "301 Moved Permanently"
        assert dict(web.ctx.headers)["Location"] == "http://openlibrary.org/works/OL1W"

    @pytest.mark.parametrize("query", ["", "edition=key:/books/OL1M", "edition=ia:here"])
    def test_a_page_that_stays_loads_no_works(self, query):
        with patch.object(code, "get_document") as mock_get_document:
            assert self._get("/works/OL1W", query) is None
        mock_get_document.assert_not_called()

    def test_the_query_cannot_choose_the_host(self):
        self._edition("/books/OL2M", ["/works/OL2W"], ocaid="moved")
        location = self._get("/works/OL1W", "edition=ia:moved&next=//example.com/")
        assert location == "/works/OL2W?edition=ia:moved&next=//example.com/"


class TestGenericEditSpamCheck:
    """POST to ?m=edit runs the spam check on every page, not only profiles."""

    @pytest.fixture
    def saved(self, monkeypatch):
        saved = Mock(return_value="saved")
        monkeypatch.setattr(code.core.edit, "POST", saved)
        monkeypatch.setattr(web, "input", lambda *a, **kw: web.storage(title="x"))
        monkeypatch.setattr(code, "render_template", lambda *a, **kw: "rejected")
        return saved

    @pytest.mark.parametrize("key", ["/works/OL1W", "/books/OL1M", "/authors/OL1A", "/people/foo", "/people/foo/lists/OL1L", "/about"])
    def test_spam_is_refused_on_every_page(self, monkeypatch, saved, key):
        monkeypatch.setattr(code.spamcheck, "is_spam", lambda i, allow_privileged_edits=False: True)
        assert code.edit().POST(key) == "rejected"
        saved.assert_not_called()

    @pytest.mark.parametrize("key", ["/works/OL1W", "/people/foo", "/about"])
    def test_clean_edit_is_saved(self, monkeypatch, saved, key):
        monkeypatch.setattr(code.spamcheck, "is_spam", lambda i, allow_privileged_edits=False: False)
        assert code.edit().POST(key) == "saved"

    @pytest.mark.parametrize(("key", "privileged"), [("/works/OL1W", True), ("/about", True), ("/people/foo", False)])
    def test_staff_exemption_applies_outside_profiles(self, monkeypatch, saved, key, privileged):
        """Admins and librarians keep editing wiki and record pages; profile edits stay as strict as before."""
        is_spam = Mock(return_value=False)
        monkeypatch.setattr(code.spamcheck, "is_spam", is_spam)
        code.edit().POST(key)
        assert is_spam.call_args.kwargs["allow_privileged_edits"] is privileged


class TestEditLinkFields:
    @pytest.fixture
    def core_post(self, monkeypatch):
        core_post = Mock(return_value="saved")
        monkeypatch.setattr(code.core.edit, "POST", core_post)
        monkeypatch.setattr(code.spamcheck, "is_spam", lambda *a, **kw: False)
        monkeypatch.setattr(web.ctx, "headers", [], raising=False)
        return core_post

    def _post(self, monkeypatch, **fields):
        monkeypatch.setattr(code.web, "input", lambda **kw: web.storage(fields))
        return code.edit().POST("/people/reader")

    @pytest.mark.parametrize(
        "fields",
        [
            {"website#0": "javascript:alert(1)"},
            {"website": "data:text/html,x"},
            {"website#0": "example.com"},
            {"website#0": "https://"},
            {"website#0": "https://example.com/", "website#1": "example.com"},
            {"wikipedia": "JavaScript:alert(1)"},
            {"links#0.title": "Site", "links#0.url": " javascript:alert(1)"},
            {"links#[row_links].url": "vbscript:x"},
        ],
    )
    def test_link_that_is_not_an_http_url_is_rejected_before_saving(self, monkeypatch, core_post, fields):
        with pytest.raises(web.badrequest):
            self._post(monkeypatch, **fields)
        core_post.assert_not_called()

    @pytest.mark.parametrize(
        "fields",
        [
            {"website#0": "https://example.com/"},
            {"website#0": " https://example.com/ "},
            {"website#0": ""},
            {"website#0": " "},
            {"wikipedia": "https://en.wikipedia.org/wiki/Kabita"},
            {"links#0.url": "http://example.com/"},
            {"description": "javascript: the good parts"},
        ],
    )
    def test_other_values_save(self, monkeypatch, core_post, fields):
        assert self._post(monkeypatch, **fields) == "saved"


class TestEditRedirectParameter:
    @pytest.fixture
    def core_post(self, monkeypatch):
        core_post = Mock(return_value="saved")
        monkeypatch.setattr(code.core.edit, "POST", core_post)
        monkeypatch.setattr(code.spamcheck, "is_spam", lambda *a, **kw: False)
        return core_post

    def _post(self, monkeypatch, redirect):
        monkeypatch.setattr(web.ctx, "headers", [], raising=False)
        monkeypatch.setattr(code.web, "input", lambda **kw: web.storage(kw, redirect=redirect))
        return code.edit().POST("/people/reader")

    @pytest.mark.parametrize("redirect", [None, "/people/reader/books"])
    def test_same_site_redirect_saves(self, monkeypatch, core_post, redirect):
        assert self._post(monkeypatch, redirect) == "saved"
        core_post.assert_called_once()

    @pytest.mark.parametrize("redirect", ["https://example.com/", "//example.com/", "javascript:alert(1)"])
    def test_off_site_redirect_is_rejected_before_saving(self, monkeypatch, core_post, redirect):
        with pytest.raises(web.badrequest):
            self._post(monkeypatch, redirect)
        core_post.assert_not_called()
