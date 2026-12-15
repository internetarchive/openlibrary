"""Regression test for GHSA-g4jq-x9h7-2qh7 (stored XSS via javascript: link URLs).

The advisory fix (PR #1) guards the five record/profile render sinks with
``is_http_url`` but MISSED a sixth: ``templates/diff.html``'s ``diff_display``
``name == "links"`` branch (``<a href="$value.url">``), reached through the
PUBLIC ``?m=diff`` view. A stored ``javascript:`` link URL is rendered there as
a live script link, same stored-XSS class as the other sinks.

This renders the REAL ``diff.html`` template over a one-link-added diff and
asserts the link URL is only emitted as an ``href`` when it is an http(s) URL.
It FAILS on the unguarded template and PASSES once the ``is_http_url`` guard is
added to the links branch.
"""

import pytest
import web


class _Link:
    """A link item as diff_display sees it: a Thing-like object (NOT a dict,
    so it falls through to the ``name == "links"`` branch) exposing .url/.title."""

    def __init__(self, url, title):
        self.url = url
        self.title = title


class _Thing:
    """Minimal stand-in for an infogami version/Thing for diff.html.

    Deliberately NOT a dict subclass (web.storage is), so link items and the
    thing itself take the same template branches the real objects take.
    """

    def __init__(self, key, type_key, revision, **fields):
        self.key = key
        self.type = _Thing.__new__(_Thing)
        self.type.key = type_key
        self.revision = revision
        self.created = None
        self.author = None
        self._fields = fields

    def keys(self):
        return list(self._fields)

    def __getitem__(self, k):
        return self._fields[k]

    def get(self, k, default=None):
        return self._fields.get(k, default)

    def dict(self):
        return dict(self._fields)


@pytest.fixture
def _diff_globals(monkeypatch):
    """Neutralise the db-touching template globals diff.html pulls in so the
    render exercises only the diff_display links branch under test."""
    g = web.template.Template.globals
    monkeypatch.setitem(g, "get_version", lambda *a, **k: None)
    monkeypatch.setitem(g, "get_expected_type", lambda *a, **k: "/type/string")
    monkeypatch.setitem(g, "changequery", lambda *a, **k: "#")
    monkeypatch.setitem(g, "datestr", lambda *a, **k: "")


def _render_links_diff(render_template, url):
    old = _Thing("/works/OL1W", "/type/work", 1, links=[])
    new = _Thing("/works/OL1W", "/type/work", 2, links=[_Link(url, "EvilSite")])
    return str(render_template("diff", old, new, show_header=False))


@pytest.mark.usefixtures("_diff_globals")
def test_diff_drops_javascript_link_url(render_template):
    html = _render_links_diff(render_template, "javascript:alert(1)")
    assert 'href="javascript:alert(1)"' not in html
    assert "href=javascript" not in html.replace('"', "")
    # The title is still shown (as plain text) so the diff stays readable.
    assert "EvilSite" in html


@pytest.mark.usefixtures("_diff_globals")
def test_diff_keeps_http_link_url(render_template):
    html = _render_links_diff(render_template, "https://example.com/")
    assert '<a href="https://example.com/">EvilSite</a>' in html
