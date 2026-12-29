"""The Templetor recent-changes templates, which web.py's pages and record histories still render."""

from types import SimpleNamespace

import pytest
import web

AUTHOR = SimpleNamespace(url=lambda: "/authors/OL1A", name="<b>Ann</b>")


def page(key):
    record_type = {"authors": "author", "books": "edition", "works": "work"}[key.split("/")[1]]
    return SimpleNamespace(key=key, type=SimpleNamespace(key=f"/type/{record_type}"))


def render(render_template, name, *args):
    return " ".join(str(render_template(name, *args)).split())


@pytest.fixture(autouse=True)
def english(request_context_fixture):
    request_context_fixture(lang="en")


@pytest.mark.parametrize(("count", "modified"), [(1, "1 record modified."), (3, "3 records modified.")])
def test_undo_links_to_the_change_it_undid(count, modified, render_template, monkeypatch):
    # The page's header and record table are templates of their own.
    monkeypatch.setitem(web.template.Template.globals, "render_template", lambda *args, **kwargs: "")
    parent = SimpleNamespace(url=lambda: "/recentchanges/2026/01/01/merge-authors/7?a=1&b=2", kind="merge-authors")
    change = SimpleNamespace(get_parent_changeset=lambda: parent, changes=[{}] * count)

    html = render(render_template, "recentchanges/undo/view", change)

    assert 'Undo of <a href="/recentchanges/2026/01/01/merge-authors/7?a=1&amp;b=2">Merge Authors</a>.' in html
    assert modified in html


@pytest.mark.parametrize("homepath", ["", "/ol"])
@pytest.mark.parametrize("kind", ["default", "add-book", "edit-book"])
def test_record_links_keep_the_homepath(kind, homepath, render_template, monkeypatch):
    monkeypatch.setitem(web.ctx, "homepath", homepath)
    doc = SimpleNamespace(key="/books/OL1M", type=SimpleNamespace(key="/type/edition"), title="A Book", revision=2)
    change = SimpleNamespace(changes=[{}], get_changes=lambda: [doc], url=lambda: "/change")

    html = render(render_template, f"recentchanges/{kind}/path", change)

    assert f'<a href="{homepath}/books/OL1M" class="datalink" title="/books/OL1M">A Book</a>' in html
    assert f'href="{homepath}/books/OL1M?m=diff&amp;b=2"' in html


@pytest.mark.parametrize(
    ("key", "comment"),
    [
        ("/books/OL1M", "Added new edition."),
        ("/works/OL1W", "Added new work."),
        ("/authors/OL1A", "Added new author."),
        (
            None,
            (
                'Added <a href="/books/OL1M">2001 Tor; Orb</a> edition of <a href="/works/OL1W">&lt;i&gt;Work&lt;/i&gt;</a>, '
                'and added a new author <a href="/authors/OL1A">&lt;b&gt;Ann&lt;/b&gt;</a>.'
            ),
        ),
    ],
)
def test_added_book_comment(key, comment, render_template):
    change = SimpleNamespace(
        get_work=lambda: SimpleNamespace(url=lambda: "/works/OL1W", title="<i>Work</i>"),
        get_edition=lambda: SimpleNamespace(url=lambda: "/books/OL1M", publishers=["Tor", "Orb"], publish_date="2001"),
        get_author=lambda: AUTHOR,
    )
    assert render(render_template, "recentchanges/add-book/comment", change, key and page(key)) == comment


@pytest.mark.parametrize(
    ("kind", "key", "comment"),
    [
        ("merge-authors", None, "Merged duplicate author records."),
        ("merge-works", None, "Merged duplicate work records."),
        ("merge-authors", "/authors/OL1A", "Merged 2 duplicate author records into this primary."),
        ("merge-authors", "/authors/OL2A", "Marked as duplicate."),
        ("merge-authors", "/works/OL1W", "Merged work into primary author record."),
    ],
)
def test_merge_comment(kind, key, comment, render_template):
    change = SimpleNamespace(kind=kind, data={"master": "/authors/OL1A", "duplicates": ["/authors/OL2A", "/authors/OL3A"]}, url=lambda: "/change?a=1&b=2")
    expected = comment + (' See <a href="/change?a=1&amp;b=2">details</a>.' if key else "")
    assert render(render_template, "recentchanges/merge/comment", change, key and page(key)) == expected


@pytest.mark.parametrize(
    ("revision", "added", "removed", "comment"),
    [
        (1, None, None, "Created a new list."),
        (2, "seed", None, 'Added <a href="/works/OL1W">&lt;i&gt;Work&lt;/i&gt;</a> to the list.'),
        (2, None, "seed", 'Removed <a href="/works/OL1W">&lt;i&gt;Work&lt;/i&gt;</a> from the list.'),
        (2, None, None, "Updated list."),
    ],
)
def test_list_comment(revision, added, removed, comment, render_template):
    seed = SimpleNamespace(url="/works/OL1W", title="<i>Work</i>")
    change = SimpleNamespace(
        get_list=lambda: SimpleNamespace(revision=revision),
        get_added_seed=lambda: added and seed,
        get_removed_seed=lambda: removed and seed,
        comment="Updated list.",
    )
    assert render(render_template, "recentchanges/lists/comment", change) == comment
