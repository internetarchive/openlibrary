import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from scripts import page_snapshots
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
    assert normalize_html(prod) == normalize_html(testing, non_production=True)


def test_normalize_html_ignores_per_request_values():
    a = page('<div class="analytics-stats-time-calculator" data-time="12"></div><script type="application/json" id="ol-sentry-config">{"dsn": "a"}</script>')
    b = page('<div class="analytics-stats-time-calculator" data-time="340"></div><script type="application/json" id="ol-sentry-config">{"dsn": "b"}</script>')
    assert normalize_html(a) == normalize_html(b)


def test_normalize_html_keeps_robots_between_production_captures():
    indexed = page("", head='<meta name="robots" content="index">')
    hidden = page("", head='<meta name="robots" content="noindex">')
    assert normalize_html(indexed) != normalize_html(hidden)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("<h1>Authors</h1>", "<h1>Writers</h1>"),
        ('<a href="/tags">Tags</a>', '<a href="/tags?page=2">Tags</a>'),
        ('<div class="a b"></div>', '<div class="a"></div>'),
        ("<p>One</p>", "<p>One</p><p>Two</p>"),
        ('<link rel="canonical" href="https://openlibrary.org/x">', '<link rel="canonical" href="https://web:8080/x">'),
        ('<script>const config = {"dsn": 1};</script>', '<script>const config = {"dsn": 2};</script>'),
        ("<p>9780140328721</p>", "<p>9780140328722</p>"),
        ("<p>1234567</p>", "<p>7654321</p>"),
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


def snapshot(root: Path, label: str, pages: dict[str, str], redirects: list[int] | None = None) -> None:
    folder = root / label
    folder.mkdir(parents=True)
    for path, body in pages.items():
        (folder / f"{slug(path)}.raw.html").write_text(page(body))
    index = {path: {"status": 200, "redirects": redirects or [], "final_path": path} for path in pages}
    base = "http://localhost:8080"
    (folder / "index.json").write_text(json.dumps({"base": base, "pages": index}))


def run_compare(monkeypatch, root: Path, *argv: str) -> int | str:
    monkeypatch.setattr(page_snapshots, "ROOT", root)
    monkeypatch.setattr("sys.argv", ["page_snapshots.py", "compare", *argv])
    try:
        page_snapshots.main()
    except SystemExit as e:
        return e.code or 0
    return 0


def test_compare_exits_0_when_every_page_matches(tmp_path, monkeypatch):
    snapshot(tmp_path, "before", {"/a": "<p>x</p>"})
    snapshot(tmp_path, "after", {"/a": "<p>x</p>"})
    assert run_compare(monkeypatch, tmp_path, "before", "after") == 0
    summary = json.loads((tmp_path / "compare-before-vs-after" / "summary.json").read_text())
    assert summary["pages"][0]["same"] is True


def test_compare_exits_1_and_reports_differences_and_missing_paths(tmp_path, monkeypatch):
    snapshot(tmp_path, "before", {"/a": "<p>x</p>", "/gone": "<p>y</p>"})
    snapshot(tmp_path, "after", {"/a": "<p>changed</p>"})
    assert run_compare(monkeypatch, tmp_path, "before", "after") == 1
    out = tmp_path / "compare-before-vs-after"
    summary = json.loads((out / "summary.json").read_text())
    assert summary["pages"][0]["html_lines_changed"] == 2
    assert summary["not_captured"] == {"before": [], "after": ["/gone"]}
    assert (out / "a.diff").exists()


def test_a_changed_screenshot_region_alone_is_a_difference():
    side = {"status": 200, "final_path": "/a", "aria": "a.aria.yml", "screenshot": "a.png"}
    assert page_snapshots.Result("/a", side, side, html_lines=0, aria_lines=0, pixels=0.0, regions=0).same
    assert not page_snapshots.Result("/a", side, side, html_lines=0, aria_lines=0, pixels=0.02, regions=1).same


def test_compare_catches_a_changed_redirect(tmp_path, monkeypatch):
    snapshot(tmp_path, "before", {"/a": "<p>x</p>"}, redirects=[301])
    snapshot(tmp_path, "after", {"/a": "<p>x</p>"}, redirects=[302])
    assert run_compare(monkeypatch, tmp_path, "before", "after") == 1


def test_compare_clears_files_from_an_earlier_run(tmp_path, monkeypatch):
    snapshot(tmp_path, "before", {"/a": "<p>x</p>"})
    snapshot(tmp_path, "after", {"/a": "<p>x</p>"})
    stale = tmp_path / "compare-before-vs-after" / "a.png"
    stale.parent.mkdir()
    stale.write_bytes(b"old")
    run_compare(monkeypatch, tmp_path, "before", "after")
    assert not stale.exists()
