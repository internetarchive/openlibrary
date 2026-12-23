"""Tests for /tasks/fill, the form a book page's drawer loads for one empty field and posts its answer to."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast
from unittest.mock import patch

import pytest
import web
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openlibrary.contribute import book_page, save
from openlibrary.fastapi.auth import AuthenticatedUser
from openlibrary.fastapi.shared.dependencies import get_client_ip

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from openlibrary.fastapi.auth import AuthenticatedUser

URL = "/tasks/fill/OL1M/publishers"


class FakeEdition(dict):
    key = "/books/OL1M"
    type = web.storage(key="/type/edition")


class FakeSite:
    def __init__(self, edition):
        self.edition = edition

    def versions(self, query):
        return [web.storage(revision=3)] if query["key"] == "/books/OL1M" else []

    def get(self, key, revision=None):
        return self.edition if (key, revision) == ("/books/OL1M", 3) else None


@pytest.fixture
def fill(fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser):
    """The routes with an edition that has no publisher, and everything below them stubbed. Yields the stubs by name."""
    targets = {
        "site": "openlibrary.fastapi.tasks.site",
        "spam": "openlibrary.fastapi.tasks.spamcheck.is_spam",
        "render": "openlibrary.fastapi.tasks.render_jinja_template",
        "form": "openlibrary.fastapi.tasks.contribute.build_fill_context",
        "done": "openlibrary.fastapi.tasks.contribute.build_fill_done",
        "open": "openlibrary.fastapi.tasks.book_page.open_fields",
        "save": "openlibrary.fastapi.tasks.save.save_answer",
        "undo": "openlibrary.fastapi.tasks.save.undo_answer",
        "notfound": "openlibrary.fastapi.tasks.initiatives.record_not_found",
        "listing": "openlibrary.fastapi.tasks.initiatives.listing",
    }
    patches = {name: patch(target) for name, target in targets.items()}
    stubs = {name: p.start() for name, p in patches.items()}
    stubs["site"].get.return_value = FakeSite(FakeEdition(publish_date="2001"))
    stubs["spam"].return_value = False
    stubs["render"].side_effect = lambda template, **_kw: template
    stubs["open"].return_value = ["languages"]
    stubs["listing"].return_value = None
    # mock_authenticated_user clears the overrides when the test ends.
    # TestClient.app is typed as a bare ASGI app.
    cast(FastAPI, fastapi_client.app).dependency_overrides[get_client_ip] = lambda: "203.0.113.7"
    yield stubs
    for p in patches.values():
        p.stop()


def test_the_form_needs_a_signed_in_member(fastapi_client: TestClient):
    assert fastapi_client.get(URL).status_code == 401
    assert fastapi_client.post(URL, data={"value": "Penguin"}).status_code == 401


def test_a_field_the_book_page_does_not_ask_for_is_not_found(fastapi_client: TestClient, fill):
    assert "isbn" not in book_page.FIELDS
    assert fastapi_client.get("/tasks/fill/OL1M/isbn").status_code == 404
    assert fastapi_client.get("/tasks/fill/OL2M/publishers").status_code == 404
    assert fastapi_client.get("/tasks/fill/OL1W/publishers").status_code == 422


def test_an_empty_field_gets_its_form(fastapi_client: TestClient, fill):
    response = fastapi_client.get(URL)
    assert (response.status_code, response.text) == (200, "contribute/fill.html.jinja")
    assert fill["form"].call_args.args[1] == "publishers"


def test_a_field_filled_in_the_meantime_says_so_and_moves_on(fastapi_client: TestClient, fill):
    response = fastapi_client.get("/tasks/fill/OL1M/publish_date")
    assert response.text == "contribute/fill.html.jinja"
    assert fill["form"].call_args.args[1] == "languages"
    assert fill["form"].call_args.kwargs["receipt"]["outcome"] == "filled"
    fastapi_client.post("/tasks/fill/OL1M/publish_date", data={"value": "2002"})
    assert not fill["save"].called


def test_an_answer_saves_as_a_book_page_edit_and_opens_the_next_field(fastapi_client: TestClient, fill, mock_authenticated_user: AuthenticatedUser):
    response = fastapi_client.post(URL, data={"value": "Penguin", "note": "From the title page"})
    assert (response.status_code, response.text) == (200, "contribute/fill.html.jinja")
    assert fill["save"].call_args.args[1:5] == ("publishers", "Penguin", "Publisher", "From the title page")
    assert fill["save"].call_args.kwargs == {"initiative": "", "door": book_page.DOOR}
    context = fill["form"].call_args.kwargs
    assert fill["form"].call_args.args[1] == "languages"
    assert context["receipt"] == {"field": "publishers", "label": "Publisher", "outcome": "saved", "value": "Penguin"}
    assert context["trail"] == "publishers.saved"
    assert [step["state"] for step in context["steps"]] == ["saved", "current"]


def test_the_last_open_field_ends_the_run(fastapi_client: TestClient, fill):
    fill["open"].return_value = ["publishers"]
    response = fastapi_client.post(URL, data={"value": "Penguin", "trail": "publish_date.saved"})
    assert response.text == "contribute/fill_done.html.jinja"
    fld, outcome, value, trail = fill["done"].call_args.args[:4]
    assert (fld, outcome, value, trail) == ("publishers", "saved", "Penguin", {"publish_date": "saved", "publishers": "saved"})


def test_a_skipped_field_is_not_offered_again_in_the_run(fastapi_client: TestClient, fill):
    fill["open"].return_value = ["publishers", "languages", "number_of_pages"]
    fastapi_client.post(URL, data={"value": "Penguin", "trail": "languages.skipped"})
    assert fill["form"].call_args.args[1] == "number_of_pages"


def test_an_answer_that_cannot_be_stored_hands_the_form_back(fastapi_client: TestClient, fill):
    fill["save"].side_effect = save.InvalidAnswer("Fill in an answer.")
    response = fastapi_client.post(URL, data={"value": " ", "note": "n"})
    assert (response.status_code, response.text) == (422, "contribute/fill.html.jinja")
    assert {k: fill["form"].call_args.kwargs[k] for k in ("error", "value", "note")} == {"error": "Fill in an answer.", "value": " ", "note": "n"}


def test_not_found_is_noted_without_an_edit(fastapi_client: TestClient, fill, mock_authenticated_user: AuthenticatedUser):
    response = fastapi_client.post(URL, data={"then": "notfound", "note": "Checked WorldCat"})
    assert response.status_code == 200
    assert fill["notfound"].call_args.args[1:] == ("/books/OL1M", "publishers", mock_authenticated_user.user_key, "Checked WorldCat")
    assert fill["notfound"].call_args.kwargs == {"door": book_page.DOOR}
    assert fill["form"].call_args.kwargs["receipt"]["outcome"] == "notfound"
    assert not fill["save"].called


def test_a_spam_answer_is_refused(fastapi_client: TestClient, fill):
    fill["spam"].return_value = True
    assert fastapi_client.post(URL, data={"value": "buy pills"}).status_code == 403
    assert not fill["save"].called


def test_undo_asks_for_the_field_again_with_the_old_answer(fastapi_client: TestClient, fill, mock_authenticated_user: AuthenticatedUser):
    fill["undo"].return_value = True
    response = fastapi_client.post(f"{URL}/undo", data={"value": "Penguin", "trail": "publish_date.saved,publishers.saved"})
    assert (response.status_code, response.text) == (200, "contribute/fill.html.jinja")
    assert fill["undo"].call_args.args[1:] == ("publishers", "Penguin", "Publisher", mock_authenticated_user.user_key)
    context = fill["form"].call_args.kwargs
    assert (fill["form"].call_args.args[1], context["value"], context["undone"]) == ("publishers", "Penguin", "publishers")
    assert context["trail"] == "publish_date.saved"


def test_undo_after_someone_else_edited_changes_nothing(fastapi_client: TestClient, fill):
    fill["undo"].return_value = False
    assert fastapi_client.post(f"{URL}/undo", data={"value": "Penguin"}).status_code == 409
