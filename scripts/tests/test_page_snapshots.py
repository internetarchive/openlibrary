from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from scripts.page_snapshots import REGION_CELL, changed_regions, clean_text, normalize_aria, normalize_html, slug, write_diff


def page(body: str, head: str = "") -> str:
    return f"<!DOCTYPE html><html><head>{head}</head><body>{body}</body></html>"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/", "_root"),
        ("/authors", "authors"),
        ("/tags?type=subject", "tags_type_subject"),
        ("/people/x/lists/", "people_x_lists"),
    ],
)
def test_slug(path, expected):
    assert slug(path) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://openlibrary.org/volunteer", "{origin}/volunteer"),
        ("https://testing.openlibrary.org/tags", "{origin}/tags"),
        ("login.php?origin=https%3A%2F%2Fopenlibrary.org", "login.php?origin={origin}"),
        ("/static/build/css/page.css?v=fbf2b3dc370d", "/static/build/css/page.css"),
        ("/static/icons/sprite.svg?v=30b9934e07bb#icon-globe", "/static/icons/sprite.svg?#icon-globe"),
        ("https://github.com/internetarchive/openlibrary/commit/7b952b1", "https://github.com/internetarchive/openlibrary/commit/{sha}"),
        ("/static/images/openlibrary-testing-192x192.png", "/static/images/openlibrary-192x192.png"),
    ],
)
def test_clean_text_removes_per_deploy_values(value, expected):
    assert clean_text(value) == expected


def test_clean_text_keeps_internal_hosts():
    assert clean_text("https://web:8080/account/login") == "https://web:8080/account/login"


def test_clean_text_keeps_ordinary_query_params():
    assert clean_text("/search?q=dune&v=2") == "/search?q=dune&v=2"


def test_normalize_html_ignores_layout_and_attribute_order():
    a = page('<div class="x" id="y">\n   Hello\n   world  </div>')
    b = page('<div id="y" class="x">Hello world</div>')
    assert normalize_html(a) == normalize_html(b)


def test_normalize_html_ignores_deploy_and_bot_dependent_parts():
    prod = page(
        '<a href="https://github.com/internetarchive/openlibrary/commit/7b952b1">7b952b1</a><input name="csrf_token" value="abc">',
        head='<meta name="sentry-trace" content="1"><link rel="stylesheet" href="/static/build/css/a.css?v=aaaaaaaa">',
    )
    testing = page(
        '<a href="https://github.com/internetarchive/openlibrary/commit/b3d72dc">b3d72dc</a><input name="csrf_token" value="xyz">'
        '<div id="donato"></div><script src="/cdn/archive.org/donate.js"></script>',
        head='<meta name="sentry-trace" content="2"><meta name="robots" content="noindex"><link rel="stylesheet" href="/static/build/css/a.css?v=bbbbbbbb">',
    )
    assert normalize_html(prod) == normalize_html(testing)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("<h1>Authors</h1>", "<h1>Writers</h1>"),
        ('<a href="/tags">Tags</a>', '<a href="/tags?page=2">Tags</a>'),
        ('<div class="a b"></div>', '<div class="a"></div>'),
        ("<p>One</p>", "<p>One</p><p>Two</p>"),
        ('<link rel="canonical" href="https://openlibrary.org/x">', '<link rel="canonical" href="https://web:8080/x">'),
    ],
)
def test_normalize_html_keeps_real_differences(before, after):
    assert normalize_html(page(before)) != normalize_html(page(after))


def test_structure_only_ignores_text_but_not_tags():
    assert normalize_html(page("<p>random author</p>"), structure_only=True) == normalize_html(page("<p>another one</p>"), structure_only=True)
    assert normalize_html(page("<p>x</p>"), structure_only=True) != normalize_html(page("<ul><li>x</li></ul>"), structure_only=True)


def test_normalize_aria_cleans_hosts():
    assert normalize_aria('- link "Volunteer":\n  - /url: https://openlibrary.org/volunteer') == [
        '- link "Volunteer":\n',
        "  - /url: {origin}/volunteer\n",
    ]


def mask_with(*boxes: tuple[int, int, int, int], size=(400, 400)) -> Image.Image:
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    for box in boxes:
        draw.rectangle(box, fill=255)
    return mask


def test_changed_regions_finds_nothing_in_an_empty_mask():
    assert changed_regions(mask_with()) == []


def test_changed_regions_keeps_distant_changes_apart():
    regions = changed_regions(mask_with((10, 10, 20, 20), (300, 300, 310, 310)))
    assert len(regions) == 2
    assert regions[0][:2] == (0, 0)


def test_changed_regions_joins_changes_in_neighbouring_cells():
    regions = changed_regions(mask_with((10, 10, 20, 20), (10 + REGION_CELL, 10, 20 + REGION_CELL, 20)))
    assert len(regions) == 1


def test_write_diff_counts_changed_lines_and_cleans_up(tmp_path: Path):
    target = tmp_path / "x.diff"
    assert write_diff(["a\n", "b\n"], ["a\n", "c\n", "d\n"], ("before", "after"), target) == 3
    assert target.exists()
    assert write_diff(["a\n"], ["a\n"], ("before", "after"), target) == 0
    assert not target.exists()
