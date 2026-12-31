"""Tests for :mod:`openlibrary.core.weekly_prompt`. See ``docs/core/database.md``.

Two layers, matching the other ``async_db`` models:

* **No-DB unit tests** run in every suite. They cover the one piece of logic
  that is this feature's reason to exist -- a nomination surviving a work merge
  by resolving its stored key on read -- by driving :meth:`get_for_prompt`
  against patched DB helpers and a real :class:`MockSite` redirect chain, so the
  resolution runs for real with no Postgres. :class:`TestTheShippedSchemaHasTheTables`
  guards ``schema.sql`` against drift with no DB either.
* **Integration tests** (``@pytest.mark.integration``, skipped by default; run
  with ``pytest -m integration``) exercise the real CRUD against an ephemeral
  Postgres loaded from ``schema.sql``.

The merge-robustness unit test is the red-first one: before
:func:`resolve_work_key` is wired into :meth:`get_for_prompt`, the read returns
the dead key and the assertion that it resolves to the survivor fails.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import os
import re
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import web

from openlibrary.core import async_db, models
from openlibrary.core.weekly_prompt import (
    PromptSubmission,
    WeeklyPrompt,
    resolve_work_key,
    resolve_work_keys,
)
from openlibrary.mocks import mock_infobase
from openlibrary.utils.request_context import site as site_var

SCHEMA_SQL = os.path.join(os.path.dirname(async_db.__file__), "schema.sql")


def make_submission(work_key: str, **overrides) -> PromptSubmission:
    """A ``PromptSubmission`` as it comes off the DB (``resolved_work_key`` unset)."""
    base = PromptSubmission(
        id=1,
        prompt_id=1,
        work_key=work_key,
        edition_key=None,
        submitter_username="alice",
        title="A Book",
        cover_id=None,
        ebook_access=None,
        created=None,
    )
    return replace(base, **overrides) if overrides else base


def _safe_reset(token) -> None:
    with contextlib.suppress(ValueError, LookupError):
        site_var.reset(token)


@pytest.fixture
def install_redirect():
    """Factory that installs a ``MockSite`` redirect chain on the ``site`` ContextVar.

    ``install_redirect(redirects, resolved)`` points each key in ``redirects`` at
    its value and declares ``resolved`` the surviving ``/type/work``. The resolver
    reads the ``site`` ContextVar, so setting it is what makes ``get_redirect_chain``
    walk this chain. Mirrors ``test_models.TestWork.test_resolve_redirect_chain``;
    the ContextVar is reset after the test so chains do not leak between tests.
    """
    tokens: list = []

    def _install(redirects: dict[str, str], resolved: str):
        type_redir = {"key": "/type/redirect"}
        type_work = {"key": "/type/work"}
        mock_site = mock_infobase.MockSite()
        for key, location in redirects.items():
            mock_site.save(web.storage({"key": key, "location": location, "type": type_redir}))
        mock_site.save(web.storage({"key": resolved, "type": type_work}))
        # MockSite stands in for a real infobase Site in these tests.
        tokens.append(site_var.set(mock_site))  # type: ignore[arg-type]
        return mock_site

    yield _install
    for token in reversed(tokens):
        _safe_reset(token)


@pytest.fixture
def helpers():
    """Patch the DB helpers the model imports, so no connection is opened."""
    with (
        patch("openlibrary.core.weekly_prompt.fetch_all", new_callable=AsyncMock) as fetch_all,
        patch("openlibrary.core.weekly_prompt.fetch_one", new_callable=AsyncMock) as fetch_one,
        patch("openlibrary.core.weekly_prompt.fetch_val", new_callable=AsyncMock) as fetch_val,
    ):
        yield SimpleNamespace(fetch_all=fetch_all, fetch_one=fetch_one, fetch_val=fetch_val)


class TestResolveWorkKey:
    def test_a_merged_key_resolves_to_the_survivor(self, install_redirect):
        install_redirect({"/works/OL1W": "/works/OL2W"}, resolved="/works/OL2W")
        assert resolve_work_key("/works/OL1W") == "/works/OL2W"

    def test_a_multi_hop_chain_resolves_to_the_end(self, install_redirect):
        install_redirect(
            {"/works/OL1W": "/works/OL2W", "/works/OL2W": "/works/OL3W"},
            resolved="/works/OL3W",
        )
        assert resolve_work_key("/works/OL1W") == "/works/OL3W"

    def test_a_live_key_resolves_to_itself(self, install_redirect):
        install_redirect({}, resolved="/works/OL9W")
        assert resolve_work_key("/works/OL9W") == "/works/OL9W"

    def test_no_request_context_falls_back_to_the_stored_key(self):
        """``site`` unset (a cron, a shell): the stored key is the best answer,
        not a crash. A broken chain for one nomination must never fail a read."""
        assert resolve_work_key("/works/OL1W") == "/works/OL1W"

    def test_resolve_work_keys_batches_one_get_many_and_walks_only_redirects(self, install_redirect, monkeypatch):
        """Many keys resolve in a single ``get_many``; only a redirect pays for a walk.

        This is the perf fix: the common (no-merge) case must not be one Infobase
        round trip per nomination.
        """
        mock_site = install_redirect({"/works/OL1W": "/works/OL2W"}, resolved="/works/OL2W")
        mock_site.save(web.storage({"key": "/works/OL3W", "type": {"key": "/type/work"}}))

        get_many_calls = {"n": 0}
        original_get_many = mock_site.get_many

        def counting_get_many(keys):
            get_many_calls["n"] += 1
            return original_get_many(keys)

        monkeypatch.setattr(mock_site, "get_many", counting_get_many)

        walked = []
        original_walk = models.Work.get_redirect_chain

        def spy_walk(key):
            walked.append(key)
            return original_walk(key)

        monkeypatch.setattr(models.Work, "get_redirect_chain", staticmethod(spy_walk))

        # The repeated OL1W also proves de-duplication of the input.
        result = resolve_work_keys(["/works/OL1W", "/works/OL3W", "/works/OL1W"])

        assert result == {"/works/OL1W": "/works/OL2W", "/works/OL3W": "/works/OL3W"}
        assert get_many_calls["n"] == 1
        # Only the redirect pays for a chain walk; the live work (OL3W) does not.
        assert walked == ["/works/OL1W"]

    def test_resolve_work_keys_of_nothing_is_empty(self):
        assert resolve_work_keys([]) == {}


class TestGetForPromptResolvesOnRead:
    """The feature's reason to exist, and the red-first test.

    A nomination is stored against the work as nominated; when that work is
    later merged, the stored key becomes a ``/type/redirect``. Reading the
    prompt must still surface the surviving work, not the dead key.
    """

    @pytest.mark.asyncio
    async def test_a_nomination_whose_work_was_merged_resolves_to_the_survivor(self, helpers, install_redirect):
        helpers.fetch_all.return_value = [make_submission("/works/OL1W")]
        install_redirect({"/works/OL1W": "/works/OL2W"}, resolved="/works/OL2W")

        subs = await PromptSubmission.get_for_prompt(prompt_id=1)

        assert len(subs) == 1
        # work_key is preserved as-nominated; resolved_work_key is the survivor.
        assert subs[0].work_key == "/works/OL1W"
        assert subs[0].resolved_work_key == "/works/OL2W"

    @pytest.mark.asyncio
    async def test_resolve_false_copies_the_stored_key_unchanged(self, helpers, install_redirect):
        """``resolve=False`` skips Infobase entirely, even when a redirect exists."""
        helpers.fetch_all.return_value = [make_submission("/works/OL1W")]
        install_redirect({"/works/OL1W": "/works/OL2W"}, resolved="/works/OL2W")

        subs = await PromptSubmission.get_for_prompt(prompt_id=1, resolve=False)

        assert subs[0].resolved_work_key == "/works/OL1W"

    @pytest.mark.asyncio
    async def test_a_live_nomination_resolves_to_itself(self, helpers, install_redirect):
        helpers.fetch_all.return_value = [make_submission("/works/OL2W")]
        install_redirect({}, resolved="/works/OL2W")

        subs = await PromptSubmission.get_for_prompt(prompt_id=1)

        assert subs[0].resolved_work_key == "/works/OL2W"


class TestDedupeAcrossAMerge:
    """A patron's own nominations that resolve to the same work collapse to one.

    The UNIQUE constraint is on the stored key, so it cannot stop a patron
    nominating a work and then, after a merge, nominating the survivor under its
    new key. Two stored rows then resolve to one book, and the read must show it
    once -- while two *different* patrons on the same work stay two.
    """

    @pytest.mark.asyncio
    async def test_a_patrons_two_rows_resolving_to_one_work_collapse(self, helpers, install_redirect):
        helpers.fetch_all.return_value = [
            make_submission("/works/OL1W", id=1, submitter_username="alice"),
            make_submission("/works/OL2W", id=2, submitter_username="alice"),
        ]
        install_redirect({"/works/OL1W": "/works/OL2W"}, resolved="/works/OL2W")

        subs = await PromptSubmission.get_for_prompt(prompt_id=1)

        assert len(subs) == 1
        # The earliest row is kept (list is oldest-first).
        assert subs[0].id == 1
        assert subs[0].resolved_work_key == "/works/OL2W"

    @pytest.mark.asyncio
    async def test_two_patrons_on_the_same_resolved_work_are_both_kept(self, helpers, install_redirect):
        helpers.fetch_all.return_value = [
            make_submission("/works/OL1W", id=1, submitter_username="alice"),
            make_submission("/works/OL2W", id=2, submitter_username="bob"),
        ]
        install_redirect({"/works/OL1W": "/works/OL2W"}, resolved="/works/OL2W")

        subs = await PromptSubmission.get_for_prompt(prompt_id=1)

        assert len(subs) == 2
        assert {s.submitter_username for s in subs} == {"alice", "bob"}
        assert all(s.resolved_work_key == "/works/OL2W" for s in subs)


class TestCreateNormalizesCreated:
    @pytest.mark.asyncio
    async def test_a_timezone_aware_created_is_stored_as_naive_utc(self, helpers):
        """The column is ``timestamp without time zone`` holding UTC; a tz-aware
        value must be converted to naive UTC, not inserted raw (which the DB
        would rotate into its session timezone)."""
        helpers.fetch_one.return_value = {"id": 7}
        # 2020-01-01 12:00 at UTC+5 is 07:00 UTC.
        aware = dt.datetime(2020, 1, 1, 12, 0, tzinfo=dt.timezone(dt.timedelta(hours=5)))

        await WeeklyPrompt.create("Scheduled", "staff", created=aware)

        _, params = helpers.fetch_one.call_args.args
        assert params["created"] == dt.datetime(2020, 1, 1, 7, 0)
        assert params["created"].tzinfo is None


class TestTheShippedSchemaHasTheTables:
    """A fresh install must get both tables, with the model's load-bearing shape,
    from ``schema.sql`` -- the ``provider_tokens`` precedent. These run with no
    database and no network."""

    @staticmethod
    def _table(name: str) -> str:
        with open(SCHEMA_SQL) as handle:
            text = handle.read()
        match = re.search(rf"^CREATE TABLE {name} \(.*?^\);", text, re.DOTALL | re.MULTILINE)
        assert match, f"no `CREATE TABLE {name}` in {SCHEMA_SQL}"
        return match.group(0)

    def test_schema_declares_weekly_prompt(self):
        ddl = self._table("weekly_prompt")
        for column in ("id", "title", "description", "creator_username", "created"):
            assert column in ddl, f"weekly_prompt is missing {column}"

    def test_schema_declares_prompt_submission(self):
        ddl = self._table("prompt_submission")
        for column in ("prompt_id", "work_key", "edition_key", "submitter_username", "title", "cover_id", "ebook_access"):
            assert column in ddl, f"prompt_submission is missing {column}"

    def test_the_submission_fk_to_its_prompt_is_declared(self):
        assert "references weekly_prompt (id)" in self._table("prompt_submission")

    def test_the_unique_constraint_the_upsert_needs_is_declared(self):
        """``add`` is ``ON CONFLICT (prompt_id, work_key, submitter_username)``.

        Without this constraint Postgres rejects that statement outright, so the
        first nomination would be a 500. Named on its own so the failure says
        *which* property went, not merely that the DDL changed."""
        assert "UNIQUE (prompt_id, work_key, submitter_username)" in self._table("prompt_submission")


@pytest.mark.integration
class TestWeeklyPromptIntegration:
    """Real CRUD against an ephemeral Postgres loaded from ``schema.sql``."""

    @pytest.mark.asyncio
    async def test_the_active_prompt_is_the_most_recent_one_that_has_gone_live(self, pg_db):
        past = dt.datetime(2020, 1, 1)
        recent = dt.datetime(2020, 6, 1)
        future = dt.datetime.now(dt.UTC).replace(tzinfo=None) + dt.timedelta(days=30)

        await WeeklyPrompt.create("Old", "staff", created=past)
        recent_id = await WeeklyPrompt.create("Current", "staff", description="this week", created=recent)
        await WeeklyPrompt.create("Scheduled", "staff", created=future)

        active = await WeeklyPrompt.get_active()
        assert active is not None
        assert active.id == recent_id
        assert active.title == "Current"
        assert active.description == "this week"

    @pytest.mark.asyncio
    async def test_no_prompt_yet_is_none(self, pg_db):
        assert await WeeklyPrompt.get_active() is None

    @pytest.mark.asyncio
    async def test_a_prompt_round_trips(self, pg_db):
        prompt_id = await WeeklyPrompt.create("Best SF novel?", "staff", description="Pick one")
        prompt = await WeeklyPrompt.get(prompt_id)
        assert prompt is not None
        assert prompt.title == "Best SF novel?"
        assert prompt.creator_username == "staff"
        assert prompt.created is not None

    @pytest.mark.asyncio
    async def test_nominate_list_count_and_withdraw(self, pg_db):
        prompt_id = await WeeklyPrompt.create("Best SF novel?", "staff")

        sub_id = await PromptSubmission.add(
            prompt_id,
            "/works/OL1W",
            "alice",
            edition_key="/books/OL1M",
            title="Dune",
            cover_id=42,
            ebook_access="borrowable",
        )
        assert sub_id is not None
        await PromptSubmission.add(prompt_id, "/works/OL2W", "bob", title="Neuromancer")

        assert await PromptSubmission.get_count(prompt_id) == 2

        subs = await PromptSubmission.get_for_prompt(prompt_id)
        assert [s.work_key for s in subs] == ["/works/OL1W", "/works/OL2W"]
        # No request context here, so resolution falls back to the stored key.
        assert subs[0].resolved_work_key == "/works/OL1W"
        assert subs[0].title == "Dune"
        assert subs[0].cover_id == 42
        assert subs[0].ebook_access == "borrowable"
        assert subs[0].edition_key == "/books/OL1M"

        assert await PromptSubmission.remove(prompt_id, "/works/OL1W", "alice") == 1
        assert await PromptSubmission.get_count(prompt_id) == 1

    @pytest.mark.asyncio
    async def test_a_repeat_nomination_is_a_no_op(self, pg_db):
        prompt_id = await WeeklyPrompt.create("Best SF novel?", "staff")

        first = await PromptSubmission.add(prompt_id, "/works/OL1W", "alice")
        again = await PromptSubmission.add(prompt_id, "/works/OL1W", "alice", title="changed my mind")

        assert first is not None
        assert again is None  # ON CONFLICT DO NOTHING
        assert await PromptSubmission.get_count(prompt_id) == 1

    @pytest.mark.asyncio
    async def test_two_patrons_may_nominate_the_same_work(self, pg_db):
        prompt_id = await WeeklyPrompt.create("Best SF novel?", "staff")

        assert await PromptSubmission.add(prompt_id, "/works/OL1W", "alice") is not None
        assert await PromptSubmission.add(prompt_id, "/works/OL1W", "bob") is not None
        assert await PromptSubmission.get_count(prompt_id) == 2

    @pytest.mark.asyncio
    async def test_merge_robustness_end_to_end(self, pg_db, install_redirect):
        """A real stored nomination whose work is merged resolves to the survivor.

        The whole point of the feature, proved against the real table and the
        real redirect resolver together.
        """
        prompt_id = await WeeklyPrompt.create("Best SF novel?", "staff")
        await PromptSubmission.add(prompt_id, "/works/OL1W", "alice", title="Dune")

        install_redirect({"/works/OL1W": "/works/OL2W"}, resolved="/works/OL2W")

        subs = await PromptSubmission.get_for_prompt(prompt_id)
        assert subs[0].work_key == "/works/OL1W"
        assert subs[0].resolved_work_key == "/works/OL2W"
