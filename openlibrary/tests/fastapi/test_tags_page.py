"""`/tags` and `/tag/add` on FastAPI, and their web.py handlers.

Both servers render the same Jinja templates until ops routes these paths to
FastAPI in production. The shell around the pages is tested in
`test_site_page.py`.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import web
from fastapi.testclient import TestClient

from openlibrary.core.jinja import render_jinja_template
from openlibrary.fastapi.tags import pages
from openlibrary.plugins.upstream import addtag
from openlibrary.plugins.upstream.tag_dashboard import build_tag_dashboard


class FakeTag(web.storage):
    """The fields the tag templates read, without infobase."""

    def get_most_recent_change(self):
        return web.storage(author=None)

    def url(self, **params):
        query = "?" + "&".join(f"{k}={v}" for k, v in params.items()) if params else ""
        return f"{self.key}/{self.name}{query}"

    def is_fake_record(self):
        return False


def tag_doc(**overrides) -> FakeTag:
    tag = FakeTag(
        key="/tags/OL1T",
        type=web.storage(key="/type/tag"),
        name="Horror",
        tag_type="genre",
        slugs=["horror", "scary"],
        tag_description="Scary stories.",
        body="A *scary* story.",
        last_modified="",
    )
    tag.update(overrides)
    return tag


@pytest.fixture
def client(site_page_app) -> TestClient:
    return TestClient(site_page_app(pages))


def mock_site(**methods) -> MagicMock:
    """Patch the request-scoped site the page reads, returning the site itself."""
    current_site = MagicMock()
    for name, value in methods.items():
        getattr(current_site, name).return_value = value
    site_mock = MagicMock()
    site_mock.get.return_value = current_site
    patcher = patch("openlibrary.fastapi.tags.site", site_mock)
    patcher.start()
    return current_site


@pytest.fixture(autouse=True)
def stop_site_patches():
    yield
    patch.stopall()


def test_tags_index_groups_tags_by_type_and_links_their_subject_pages(client):
    current_site = mock_site(things=["/tags/OL1T"], get_many=[tag_doc()])

    response = client.get("/tags?type=genre")

    assert response.status_code == 200
    html = response.text
    assert "<title>Tags | Open Library</title>" in html
    assert '<a class="tags-dashboard__tag-name" href="/tags/OL1T">Horror</a>' in html
    assert '<a class="tags-dashboard__tag-subject" href="/subjects/genre:horror">' in html
    assert 'id="type-genre"' in html
    # The whole vocabulary is loaded so every type's count is known; the type
    # filter is then applied in Python, not in the query.
    current_site.things.assert_called_once_with({"type": "/type/tag", "limit": 1000})


def test_tags_index_counts_every_type_even_while_filtered_to_one(client):
    mock_site(
        things=["/tags/OL1T", "/tags/OL2T"],
        get_many=[tag_doc(), tag_doc(key="/tags/OL2T", name="Memoir", tag_type="subject")],
    )

    response = client.get("/tags?type=genre")

    html = response.text
    # Both types stay in the filter nav with their counts...
    assert '<span class="tags-dashboard__filter-count">1</span>' in html
    assert 'href="/tags?type=subject"' in html
    # ...but only the selected type's section is listed.
    assert 'id="type-genre"' in html
    assert 'id="type-subject"' not in html


def test_tags_index_lists_untyped_tags_in_their_own_section(client):
    """build_tag_dashboard sorts the untyped bucket last; it belongs in the listing."""
    mock_site(
        things=["/tags/OL1T", "/tags/OL2T"],
        get_many=[tag_doc(), tag_doc(key="/tags/OL2T", name="Stray", tag_type="")],
    )

    response = client.get("/tags")

    html = response.text
    assert 'id="type-none"' in html
    assert "No tag type" in html
    assert "Stray" in html
    # The untyped bucket gets no filter pill, and is not counted as a type.
    assert 'href="/tags?type="' not in html
    assert "1 type" in html


def test_tags_index_reports_an_unknown_type_as_empty(client):
    current_site = mock_site(things=["/tags/OL1T"], get_many=[tag_doc()])

    response = client.get("/tags?type=nope")

    assert response.status_code == 200
    assert "No tags found." in response.text
    current_site.things.assert_called_once_with({"type": "/type/tag", "limit": 1000})


def test_tags_index_says_so_when_the_vocabulary_is_truncated(client):
    keys = [f"/tags/OL{i}T" for i in range(1000)]
    mock_site(things=keys, get_many=[tag_doc(key=k) for k in keys])

    response = client.get("/tags")

    assert "the counts below are a floor" in response.text


def test_tags_index_hides_the_data_quality_section_when_nothing_is_flagged(client):
    """`dashboard.flags` carries all five kinds whatever the data, so a key is not a hit."""
    mock_site(things=["/tags/OL1T"], get_many=[tag_doc(tag_type="genres")])

    response = client.get("/tags")

    html = response.text
    assert "Data quality" not in html
    assert "(0)" not in html


def test_tags_index_lists_only_the_flag_kinds_that_caught_a_tag(client):
    # `genre` is the singular of the canonical `genres`, and nothing else is wrong with it.
    mock_site(things=["/tags/OL1T"], get_many=[tag_doc(tag_type="genre")])

    response = client.get("/tags")

    html = response.text
    assert "Data quality" in html
    assert "Singular tag type" in html
    assert "No description" not in html
    assert "No URL slug" not in html


def test_concurrent_tags_index_requests_each_get_only_their_own_type(site_page_app, webpy_leftovers, fetch_concurrently):
    """The type filter comes from this request: never another request's, or web.py's leftovers."""
    n = 12
    keys = [f"/tags/OL{i}T" for i in range(n)]
    mock_site(
        things=keys,
        get_many=[tag_doc(key=key, name=f"Tag {i}", tag_type=f"kind-{i}") for i, key in enumerate(keys)],
    )
    responses = fetch_concurrently(site_page_app(pages), [(f"/tags?type=kind-{i}", {}) for i in range(n)])
    for i, response in enumerate(responses):
        html = response.text
        assert response.status_code == 200
        assert webpy_leftovers not in html
        assert f'id="type-kind-{i}"' in html
        assert not any(f'id="type-kind-{j}"' in html for j in range(n) if j != i)


def test_concurrent_add_tag_requests_each_get_only_their_own_page(site_page_app, webpy_leftovers, fetch_concurrently, monkeypatch):
    """The prefilled name comes from this request: never another request's, or web.py's leftovers."""
    monkeypatch.setattr("openlibrary.fastapi.tags.get_current_user", lambda: SimpleNamespace(is_admin=lambda: False, is_curator=lambda: True))
    n = 12
    responses = fetch_concurrently(site_page_app(pages), [(f"/tag/add?name=name-{i}", {"x-user": "curator"}) for i in range(n)])
    for i, response in enumerate(responses):
        html = response.text
        assert response.status_code == 200
        assert webpy_leftovers not in html
        assert f'value="name-{i}"' in html
        assert not any(f'value="name-{j}"' in html for j in range(n) if j != i)


def test_add_tag_sends_a_visitor_to_login(client, monkeypatch):
    monkeypatch.setattr("openlibrary.fastapi.tags.get_current_user", MagicMock(side_effect=AssertionError("no account lookup for a visitor")))

    response = client.get("/tag/add", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/account/login?redirect=/tag/add"


def test_add_tag_page_requires_a_curator(client, monkeypatch):
    monkeypatch.setattr("openlibrary.fastapi.tags.get_current_user", lambda: SimpleNamespace(is_admin=lambda: False, is_curator=lambda: False))

    response = client.get("/tag/add", headers={"x-user": "patron"})

    assert response.status_code == 401


def test_add_tag_page_prefills_the_name(client, monkeypatch):
    monkeypatch.setattr("openlibrary.fastapi.tags.get_current_user", lambda: SimpleNamespace(is_admin=lambda: False, is_curator=lambda: True))

    response = client.get("/tag/add?name=Cooking", headers={"x-user": "curator"})

    assert response.status_code == 200
    html = response.text
    assert "<title>Add a tag | Open Library</title>" in html
    assert 'content="noindex,nofollow"' in html
    assert 'value="Cooking"' in html
    assert '<option value="">Select</option>' in html
    # Nothing is being edited, so no databar and no delete button
    assert "Delete Record" not in html


def test_edit_form_fills_in_the_tag_and_its_delete_button(request_context_fixture):
    request_context_fixture(lang="en")
    body = addtag.render_tag_form(
        name="Horror",
        slugs="horror, scary",
        tag_description="Scary stories.",
        body="A scary story.",
        tag_type="genre",
        is_editing=True,
        key="/tags/OL1T",
        can_delete=True,
        comment="Adding a slug",
    )

    assert "<title>" not in body  # the layout adds it, from the handler's title
    assert 'value="horror, scary"' in body
    assert 'href="/tags/OL1T?m=history"' in body
    assert "Delete Record" in body
    assert 'value="Adding a slug"' in body
    assert "By saving a change to this wiki" in body


def test_webpy_tags_index_renders_the_same_body(monkeypatch, request_context_fixture):
    request_context_fixture(lang="en")
    current_site = MagicMock()
    current_site.things.return_value = ["/tags/OL1T"]
    current_site.get_many.return_value = [tag_doc()]
    monkeypatch.setattr(addtag, "site", MagicMock(get=MagicMock(return_value=current_site)))
    for key, value in {"path": "/tags", "env": {"QUERY_STRING": "", "REQUEST_METHOD": "GET"}}.items():
        monkeypatch.setattr(web.ctx, key, value, raising=False)

    result = addtag.tags_index().GET()

    assert str(result) == render_jinja_template(
        "type/tag/index.html.jinja",
        dashboard=build_tag_dashboard([tag_doc()], truncated=False),
        tag_type=None,
        tag_types=addtag.TAG_TYPES,
        subject_tag_types=addtag.SUBJECT_SUB_TYPES,
    )
    assert result.title == "Tags"
