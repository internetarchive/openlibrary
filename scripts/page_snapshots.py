# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx2", "lxml", "pillow", "playwright"]
# ///
"""Snapshot GET pages from one server and compare them with another's.

Built for checking that a page is unchanged after it moves from web.py to FastAPI, and for
comparing testing.openlibrary.org with production. A capture saves, per path:

- the server's HTML, diffed after normalizing (whitespace, attribute order and per-deploy
  values such as asset hashes and the footer's commit are ignored);
- the page's accessibility tree (roles, names, links) as Playwright reports it;
- a full-page screenshot, with animations frozen and the donation banner hidden.

A comparison writes text diffs, an image per path (before | after | changed pixels, with
boxes around each changed region) for a pull request, and report.html with a slider.
Only GET requests are compared; forms and other POSTs are not.

    uv run scripts/page_snapshots.py capture --label before /authors /lists   # on master: FastAPI proxies these to web.py
    uv run scripts/page_snapshots.py capture --label after /authors /lists    # on your branch, after restarting
    uv run scripts/page_snapshots.py compare before after

    uv run scripts/page_snapshots.py capture --label prod --base https://openlibrary.org /tags
    uv run scripts/page_snapshots.py capture --label testing --base https://testing.openlibrary.org /tags
    uv run scripts/page_snapshots.py compare prod testing

    uv run scripts/page_snapshots.py capture --label me --cookie "session=$SESSION" /account/books   # logged in

Reading the result: `compare` prints ✓ or ✗ per path and exits 1 if any path differs or
was captured on one side only. A path is a difference if its status, redirects, HTML,
accessibility tree or screenshot changed. A path that fails (404) on both sides matches,
but `capture` and `compare` flag it, since it usually means a mistyped path. For a ✗, look in .page-snapshots/compare-A-vs-B/ at
<path>.diff (HTML), <path>.aria.diff (accessibility tree) and <path>.png (screenshots).
summary.md is a table for a pull request; summary.json has the same numbers for scripts.
Pixel changes thinner than 3 pixels are ignored as anti-aliasing, so a moved 1-2px border
shows only in the HTML diff.

Snapshots go to .page-snapshots/ (gitignored). Screenshots use the installed Google Chrome,
or Playwright's Chromium if there is none (`uvx playwright install chromium`).
"""

import argparse
import difflib
import html
import json
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx2
from lxml import etree
from lxml import html as lxml_html
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

ROOT = Path(".page-snapshots")
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"
VIEWPORT = {"width": 1280, "height": 900}

# Every Open Library host is the same site; web:8080 is left out on purpose, since it leaking into a page is a bug.
SITE_ORIGINS = ("https://openlibrary.org", "https://testing.openlibrary.org", "https://staging.openlibrary.org", "http://localhost:8080")
DROPPED_META_NAMES = {"sentry-trace", "baggage"}
# testing and staging add a robots noindex to every page, so it's ignored only for captures from them.
NON_PRODUCTION_HOSTS = {"testing.openlibrary.org", "staging.openlibrary.org"}
# Differ on every request: the server time spent on the page, and Sentry's sampling config.
VOLATILE = '//div[contains(@class, "analytics-stats-time-calculator")] | //script[@id="ol-sentry-config"]'
# The shell leaves these out when it takes the request for a bot, which production decides
# per client IP (nginx's crawler-link tagging), so one side of a comparison may lack them.
BOT_DEPENDENT = '//div[@id="donato"] | //script[contains(@src, "/cdn/archive.org/")] | //script[contains(@src, "matomoSetup")] | //link[@rel="preconnect"]'
DROPPED_ATTRIBUTES = {"nonce"}
CSRF_INPUT_NAME = re.compile(r"csrf|formkey|token", re.IGNORECASE)
ASSET_VERSION = re.compile(r"([?&])v=[0-9a-f]{6,}&?")
COMMIT = re.compile(r"(/commit/)[0-9a-f]{7,40}")
SHA_TEXT = re.compile(r"^(?=.*[a-f])[0-9a-f]{7,40}$")
ENV_CLASS = re.compile(r"^logo-txt--env-")
ENV_ICON = re.compile(r"openlibrary-(testing|dev|staging)-")

# Hidden before every screenshot: they load at random times or differ per deploy.
DEFAULT_HIDE = ["#donato", 'a[href*="/openlibrary/commit/"]']
STABILIZE_CSS = "*, *::before, *::after { animation: none !important; transition: none !important; caret-color: transparent !important; }"
# Lazy images below the fold never load in a screenshot that doesn't scroll, and the rest
# arrive at different times on each server, so load them all and wait (up to 20 seconds).
LOAD_IMAGES_JS = """async () => {
  document.querySelectorAll('img[loading="lazy"]').forEach(img => img.loading = 'eager');
  const pending = [...document.images].filter(img => !img.complete).map(img => new Promise(done => { img.onload = img.onerror = done; }));
  await Promise.race([Promise.all(pending), new Promise(done => setTimeout(done, 20000))]);
}"""
STRIP_ENV_BADGE_JS = "document.querySelectorAll('[class*=\"logo-txt--env-\"]').forEach(e => e.className = e.className.replace(/logo-txt--env-\\S+/g, ''))"

# A pixel counts as changed when the brightness (luma, which weights green most and blue
# least) of its per-channel difference exceeds this, out of 255. Changes thinner than
# OPENING_SIZE pixels (anti-aliased text edges, subpixel shifts) are dropped before counting.
PIXEL_THRESHOLD = 16
OPENING_SIZE = 3
# Changed pixels are grouped into regions on a grid of this many pixels.
REGION_CELL = 24


@dataclass
class Result:
    path: str
    a: dict
    b: dict
    html_lines: int
    aria_lines: int
    pixels: float | None
    regions: int

    @property
    def same(self) -> bool:
        same_files = all(bool(self.a.get(key)) == bool(self.b.get(key)) for key in ("aria", "screenshot"))
        same_response = all(self.a.get(key) == self.b.get(key) for key in ("status", "redirects", "final_path"))
        return same_files and same_response and not (self.html_lines or self.aria_lines or self.regions)


def slug(path: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", path.strip("/")) or "_root"


def read_paths(paths: list[str], paths_file: str | None) -> list[str]:
    if paths_file:
        for line in Path(paths_file).read_text().splitlines():
            if (line := line.strip()) and not line.startswith("#"):
                paths.append(line)
    if not paths:
        sys.exit("No paths given.")
    return [p if p.startswith("/") else "/" + p for p in paths]


def parse_cookie(cookie: str) -> dict[str, str]:
    pairs = (part.split("=", 1) for part in cookie.split(";") if "=" in part)
    return {name.strip(): value.strip() for name, value in pairs}


def clean_text(value: str) -> str:
    for origin in SITE_ORIGINS:
        value = value.replace(origin, "{origin}").replace(quote(origin, safe=""), "{origin}")
    value = ASSET_VERSION.sub(r"\1", value).rstrip("?&")
    value = COMMIT.sub(r"\1{sha}", value)
    return ENV_ICON.sub("openlibrary-", value)


def clean_attribute(name: str, value: str) -> str:
    value = clean_text(value)
    if name == "class":
        value = " ".join(sorted(c for c in value.split() if not ENV_CLASS.match(c)))
    return value


def drop_noise(root, structure_only: bool, non_production: bool) -> None:
    for el in [*root.iter(etree.Comment), *root.xpath(BOT_DEPENDENT), *root.xpath(VOLATILE)]:
        el.getparent().remove(el)
    for meta in root.xpath("//meta[@name]"):
        if meta.get("name") in DROPPED_META_NAMES or (non_production and meta.get("name") == "robots"):
            meta.getparent().remove(meta)
    if structure_only:
        for script in root.xpath("//script[not(@src)]"):
            script.getparent().remove(script)
    for el in root.xpath("//input[@name]"):
        if CSRF_INPUT_NAME.search(el.get("name", "")):
            el.set("value", "")


def render_lines(el, structure_only: bool, depth: int = 0) -> list[str]:
    """One line per tag and per text run, so a diff ignores how the source was laid out."""
    pad = "  " * depth
    attrs = [
        f'{name}="{clean_attribute(name, el.get(name))}"'
        for name in sorted(el.attrib)
        if name not in DROPPED_ATTRIBUTES and not (structure_only and name not in ("class", "id"))
    ]
    lines = [f"{pad}<{' '.join([el.tag, *attrs])}>"]
    for text, child in [(el.text, None)] + [(child.tail, child) for child in el]:
        if child is not None:
            lines.extend(render_lines(child, structure_only, depth + 1))
        if not structure_only and text and (text := " ".join(text.split())):
            lines.append(f"{pad}  {'{sha}' if SHA_TEXT.match(text) else clean_text(text)}")
    return lines


def normalize_html(page_html: str, structure_only: bool = False, non_production: bool = False) -> list[str]:
    root = lxml_html.document_fromstring(page_html)
    drop_noise(root, structure_only, non_production)
    return [line + "\n" for line in render_lines(root, structure_only)]


def normalize_aria(aria: str) -> list[str]:
    return [clean_text(line) + "\n" for line in aria.splitlines()]


def fetch_html(base: str, path: str, cookies: dict[str, str]) -> tuple[int, list[int], str, str]:
    """Status, the status of each redirect followed, final path and body."""
    try:
        with httpx2.Client(follow_redirects=True, timeout=60, cookies=cookies, headers={"User-Agent": USER_AGENT}) as client:
            response = client.get(base + path)
    except httpx2.HTTPError as e:
        sys.exit(f"Can't reach {base}{path}: {e!r}. Is the server running?")
    final = urlsplit(str(response.url))
    redirects = [hop.status_code for hop in response.history]
    return response.status_code, redirects, final.path + (f"?{final.query}" if final.query else ""), response.text


def browse(base: str, paths: list[str], cookies: dict[str, str], out_dir: Path, hide: list[str], screenshots: bool) -> dict[str, dict]:
    """Load each page in Chrome; save its accessibility tree and, unless turned off, a screenshot."""
    # Imported here so the tests, which don't install Playwright, can import this module.
    from playwright.sync_api import Error as PlaywrightError  # noqa: PLC0415
    from playwright.sync_api import sync_playwright  # noqa: PLC0415

    hide_css = "".join(f"{selector} {{ display: none !important; }}" for selector in hide)
    host = urlsplit(base).hostname
    saved: dict[str, dict] = {}
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="chrome")
        except PlaywrightError:
            browser = pw.chromium.launch()
        context = browser.new_context(viewport=VIEWPORT, user_agent=USER_AGENT, reduced_motion="reduce", device_scale_factor=1)
        context.add_cookies([{"name": n, "value": v, "domain": host, "path": "/"} for n, v in cookies.items()])
        page = context.new_page()
        for path in paths:
            try:
                page.goto(base + path, wait_until="networkidle", timeout=60_000)
                page.add_style_tag(content=STABILIZE_CSS + hide_css)
                page.evaluate(STRIP_ENV_BADGE_JS)
                page.evaluate(LOAD_IMAGES_JS)
                page.evaluate("document.fonts.ready")
                files = {"aria": f"{slug(path)}.aria.yml"}
                (out_dir / files["aria"]).write_text(page.locator("body").aria_snapshot())
                if screenshots:
                    files["screenshot"] = f"{slug(path)}.png"
                    page.screenshot(path=out_dir / files["screenshot"], full_page=True, animations="disabled", caret="hide")
            except PlaywrightError as e:
                print(f"  browser couldn't load {path}: {e.message.splitlines()[0]}")
                continue
            saved[path] = files
        browser.close()
    return saved


def capture(args) -> None:
    paths = read_paths(args.paths, args.paths_file)
    base = args.base.rstrip("/")
    cookies = parse_cookie(args.cookie or "")
    out_dir = ROOT / args.label
    out_dir.mkdir(parents=True, exist_ok=True)

    index = {}
    for path in paths:
        status, redirects, final_path, body = fetch_html(base, path, cookies)
        (out_dir / f"{slug(path)}.raw.html").write_text(body)
        index[path] = {"status": status, "redirects": redirects, "final_path": final_path}
        hops = "".join(f"{code} -> " for code in redirects)
        warning = "  (an error status: is the path right?)" if status >= 400 else ""
        print(f"  {hops}{status} {path}" + (f" -> {final_path}" if final_path != path else "") + warning)

    browsed = browse(base, paths, cookies, out_dir, DEFAULT_HIDE + args.hide, not args.no_screenshots)
    for path, files in browsed.items():
        index[path].update(files)

    (out_dir / "index.json").write_text(json.dumps({"base": base, "pages": index}, indent=2))
    print(f"Saved {len(paths)} pages to {out_dir}/")
    if failed := len(paths) - len(browsed):
        sys.exit(f"The browser couldn't load {failed} of {len(paths)} pages, so they have no screenshot or accessibility tree.")


def load(label: str) -> tuple[dict, bool]:
    """A label's pages, and whether they came from a non-production server."""
    index_file = ROOT / label / "index.json"
    if not index_file.exists():
        sys.exit(f"No snapshots labelled {label!r}; run capture first.")
    index = json.loads(index_file.read_text())
    return index["pages"], urlsplit(index["base"]).hostname in NON_PRODUCTION_HOSTS


def pad_to(img: Image.Image, width: int, height: int) -> Image.Image:
    canvas = Image.new("RGB", (width, height), "white")
    canvas.paste(img, (0, 0))
    return canvas


def changed_regions(mask: Image.Image) -> list[tuple[int, int, int, int]]:
    """Bounding boxes of the groups of changed pixels, joining cells that touch."""
    grid = mask.resize((-(-mask.width // REGION_CELL), -(-mask.height // REGION_CELL)), Image.Resampling.BOX)
    cols, rows = grid.size
    pixels = grid.load()
    assert pixels is not None
    seen: set[tuple[int, int]] = set()
    boxes = []
    for start in ((x, y) for y in range(rows) for x in range(cols)):
        if start in seen or not pixels[start]:
            continue
        stack, seen_here = [start], {start}
        while stack:
            x, y = stack.pop()
            for nx in range(max(x - 1, 0), min(x + 2, cols)):
                for ny in range(max(y - 1, 0), min(y + 2, rows)):
                    if (nx, ny) not in seen_here and pixels[nx, ny]:
                        seen_here.add((nx, ny))
                        stack.append((nx, ny))
        seen |= seen_here
        xs, ys = [c[0] for c in seen_here], [c[1] for c in seen_here]
        boxes.append((min(xs) * REGION_CELL, min(ys) * REGION_CELL, (max(xs) + 1) * REGION_CELL, (max(ys) + 1) * REGION_CELL))
    return boxes


def compare_images(a_file: Path, b_file: Path, labels: tuple[str, str], target: Path) -> tuple[float, int]:
    """Write a | b | changed pixels side by side; return the share of pixels changed and the number of changed regions."""
    a, b = Image.open(a_file).convert("RGB"), Image.open(b_file).convert("RGB")
    width, height = max(a.width, b.width), max(a.height, b.height)
    a, b = pad_to(a, width, height), pad_to(b, width, height)

    raw = ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v > PIXEL_THRESHOLD else 0)
    mask = raw.filter(ImageFilter.MinFilter(OPENING_SIZE)).filter(ImageFilter.MaxFilter(OPENING_SIZE))
    changed = mask.histogram()[255] / (width * height)
    boxes = changed_regions(mask)

    faded = Image.blend(b.convert("L").convert("RGB"), Image.new("RGB", b.size, "white"), 0.7)
    overlay = Image.composite(Image.new("RGB", b.size, (255, 190, 0)), faded, raw)
    overlay = Image.composite(Image.new("RGB", b.size, (230, 0, 160)), overlay, mask)
    draw = ImageDraw.Draw(overlay)
    for box in boxes:
        draw.rectangle(box, outline=(230, 0, 160), width=3)

    gap, header = 16, 48
    sheet = Image.new("RGB", (width * 3 + gap * 2, height + header), (245, 245, 245))
    draw = ImageDraw.Draw(sheet)
    titles = [labels[0], labels[1], f"changed: {changed:.2%} in {len(boxes)} regions (yellow: ignored as anti-aliasing)"]
    for i, (panel, title) in enumerate(zip((a, b, overlay), titles)):
        x = i * (width + gap)
        sheet.paste(panel, (x, header))
        draw.text((x + 8, 12), title, fill="black", font=ImageFont.load_default(size=24))

    # Long pages make huge sheets; GitHub shows them scaled down anyway.
    if sheet.width > 2400:
        sheet = sheet.resize((2400, round(sheet.height * 2400 / sheet.width)), Image.Resampling.LANCZOS)
    sheet.save(target, optimize=True)
    return changed, len(boxes)


def write_diff(a_lines: list[str], b_lines: list[str], names: tuple[str, str], target: Path) -> int:
    diff = list(difflib.unified_diff(a_lines, b_lines, *names, n=3))
    if diff:
        target.write_text("".join(diff))
    elif target.exists():
        target.unlink()
    return sum(1 for line in diff if line[:1] in "+-" and not line.startswith(("+++", "---")))


def compare(args) -> None:
    (a_pages, a_non_production), (b_pages, b_non_production) = load(args.a), load(args.b)
    a_dir, b_dir = ROOT / args.a, ROOT / args.b
    out_dir = ROOT / f"compare-{args.a}-vs-{args.b}"
    shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True)

    missing = {args.a: [p for p in b_pages if p not in a_pages], args.b: [p for p in a_pages if p not in b_pages]}
    for label, paths in missing.items():
        for path in paths:
            print(f"✗ {path}: not captured under {label!r}, so not compared")

    results = []
    for path in [p for p in a_pages if p in b_pages]:
        a, b, name = a_pages[path], b_pages[path], slug(path)
        names = (f"{args.a}{path}", f"{args.b}{path}")
        html_lines = write_diff(
            normalize_html((a_dir / f"{name}.raw.html").read_text(), args.structure_only, a_non_production),
            normalize_html((b_dir / f"{name}.raw.html").read_text(), args.structure_only, b_non_production),
            names,
            out_dir / f"{name}.diff",
        )
        aria_lines = 0
        if a.get("aria") and b.get("aria"):
            aria_lines = write_diff(
                normalize_aria((a_dir / a["aria"]).read_text()), normalize_aria((b_dir / b["aria"]).read_text()), names, out_dir / f"{name}.aria.diff"
            )
        pixels, regions = None, 0
        if a.get("screenshot") and b.get("screenshot"):
            pixels, regions = compare_images(a_dir / a["screenshot"], b_dir / b["screenshot"], names, out_dir / f"{name}.png")

        result = Result(path, a, b, html_lines, aria_lines, pixels, regions)
        results.append(result)
        notes = f", {pixels:.2%} of pixels in {regions} regions" if pixels is not None else ""
        if a.get("redirects") != b.get("redirects"):
            notes += f" (redirects {a.get('redirects')} vs {b.get('redirects')})"
        if a["status"] >= 400 and b["status"] >= 400:
            notes += " (an error on both sides: is the path right?)"
        for label, files in ((args.a, a), (args.b, b)):
            if not files.get("aria"):
                notes += f" (no screenshot or accessibility tree under {label!r})"
        print(f"{'✓' if result.same else '✗'} {path}: {a['status']}/{b['status']}, HTML {html_lines} lines, accessibility tree {aria_lines} lines{notes}")
        if args.show_diff and (out_dir / f"{name}.diff").exists():
            print((out_dir / f"{name}.diff").read_text())

    write_summary(out_dir, args, results, missing)
    write_report(out_dir, args, results)
    not_captured = sum(len(paths) for paths in missing.values())
    differ = sum(not r.same for r in results) + not_captured
    print(f"{differ} of {len(results) + not_captured} pages differ. In {out_dir}/: <path>.diff, <path>.aria.diff and <path>.png per page; report.html to browse.")
    if differ:
        sys.exit(1)


def write_summary(out_dir: Path, args, results: list[Result], missing: dict[str, list[str]]) -> None:
    mode = " (structure only)" if args.structure_only else ""
    lines = [
        f"Compared `{args.a}` with `{args.b}`{mode} using `scripts/page_snapshots.py`.",
        "",
        "| Path | Status | HTML lines changed | Accessibility tree lines changed | Pixels changed |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        status = str(r.a["status"]) if r.a["status"] == r.b["status"] else f"{r.a['status']} → {r.b['status']}"
        pixel_cell = f"{r.pixels:.2%} ({r.regions} regions)" if r.pixels is not None else "n/a"
        lines.append(f"| `{r.path}` | {status} | {r.html_lines} | {r.aria_lines} | {pixel_cell} |")
    for label, paths in missing.items():
        lines.extend(f"| `{path}` | not captured under `{label}` | | | |" for path in paths)
    (out_dir / "summary.md").write_text("\n".join(lines) + "\n")

    pages = [
        {
            "path": r.path,
            "same": r.same,
            "status": [r.a["status"], r.b["status"]],
            "redirects": [r.a.get("redirects"), r.b.get("redirects")],
            "final_path": [r.a["final_path"], r.b["final_path"]],
            "html_lines_changed": r.html_lines,
            "aria_lines_changed": r.aria_lines,
            "pixels_changed": r.pixels,
            "regions": r.regions,
        }
        for r in results
    ]
    (out_dir / "summary.json").write_text(json.dumps({"a": args.a, "b": args.b, "pages": pages, "not_captured": missing}, indent=2) + "\n")


REPORT_STYLE = """
body { font: 14px system-ui, sans-serif; margin: 24px; color: #222; }
table { border-collapse: collapse; margin-bottom: 32px; } td, th { border: 1px solid #ccc; padding: 4px 8px; text-align: left; }
.slider { position: relative; display: inline-block; border: 1px solid #ccc; }
.slider img { display: block; max-width: 100%; }
.slider .top { position: absolute; inset: 0; overflow: hidden; }
.compare input { width: 100%; }
pre { background: #f6f6f6; padding: 8px; overflow: auto; max-height: 400px; }
.del { color: #b00; } .add { color: #070; }
"""
REPORT_SCRIPT = """
document.querySelectorAll('.compare').forEach(c => {
  const top = c.querySelector('.top'), range = c.querySelector('input');
  const set = () => top.style.clipPath = `inset(0 ${100 - range.value}% 0 0)`;
  range.addEventListener('input', set); set();
});
"""


def diff_html(file: Path) -> str:
    if not file.exists():
        return "<p>No differences.</p>"
    rows = []
    for line in file.read_text().splitlines():
        css = "del" if line.startswith("-") and not line.startswith("---") else "add" if line.startswith("+") and not line.startswith("+++") else ""
        rows.append(f'<span class="{css}">{html.escape(line)}</span>')
    return "<pre>" + "\n".join(rows) + "</pre>"


def write_report(out_dir: Path, args, results: list[Result]) -> None:
    """A page to look through locally: a slider over each pair of screenshots, then the diffs."""
    a_rel, b_rel = Path("..") / args.a, Path("..") / args.b
    title = f"{html.escape(args.a)} vs {html.escape(args.b)}"
    headings = "".join(f"<th>{h}</th>" for h in ("Path", "Status", "HTML", "Accessibility tree", "Pixels"))
    parts = [f"<h1>{title}</h1><table><tr>{headings}</tr>"]
    for r in results:
        pixels = f"{r.pixels:.2%} in {r.regions} regions" if r.pixels is not None else "n/a"
        status = f"{r.a['status']} / {r.b['status']}"
        cells = [f'<a href="#{slug(r.path)}">{html.escape(r.path)}</a>', status, r.html_lines, r.aria_lines, pixels]
        parts.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    parts.append("</table>")
    for r in results:
        name = slug(r.path)
        parts.append(f'<h2 id="{name}">{html.escape(r.path)}</h2>')
        if r.a.get("screenshot") and r.b.get("screenshot"):
            parts.append(
                f'<p>Slide: left is {html.escape(args.a)}, right is {html.escape(args.b)}.</p><div class="compare"><div class="slider">'
                f'<img src="{b_rel / r.b["screenshot"]}"><div class="top"><img src="{a_rel / r.a["screenshot"]}"></div></div>'
                f'<input type="range" min="0" max="100" value="50"></div><p><a href="{name}.png">Side-by-side image</a></p>'
            )
        parts.append(f"<h3>HTML</h3>{diff_html(out_dir / f'{name}.diff')}<h3>Accessibility tree</h3>{diff_html(out_dir / f'{name}.aria.diff')}")
    page = f"<!DOCTYPE html><meta charset=utf-8><title>{title}</title><style>{REPORT_STYLE}</style>{''.join(parts)}<script>{REPORT_SCRIPT}</script>"
    (out_dir / "report.html").write_text(page)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    cap = sub.add_parser("capture", help="snapshot pages from one server under a label")
    cap.add_argument("paths", nargs="*", help="paths such as /authors or '/tags?type=subject'")
    cap.add_argument("--label", required=True, help="name for this snapshot, such as before, after, prod or testing")
    cap.add_argument("--base", default="http://localhost:8080", help="server to fetch from (default: %(default)s)")
    cap.add_argument("-f", "--paths-file", help="file with one path per line; # starts a comment")
    cap.add_argument("--cookie", help="Cookie header to send, such as 'testing_access_key=...'")
    cap.add_argument("--hide", action="append", default=[], help="CSS selector to remove before the screenshot (repeatable)")
    cap.add_argument("--no-screenshots", action="store_true", help="skip screenshots; still saves HTML and the accessibility tree")
    cap.set_defaults(func=capture)

    cmp_ = sub.add_parser("compare", help="diff two labels' snapshots")
    cmp_.add_argument("a", help="label of the snapshot to compare from (before)")
    cmp_.add_argument("b", help="label of the snapshot to compare to (after)")
    cmp_.add_argument("--structure-only", action="store_true", help="compare HTML tags, ids and classes only, for pages whose text changes on every load")
    cmp_.add_argument("--show-diff", action="store_true", help="also print each HTML diff")
    cmp_.set_defaults(func=compare)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
