import tomllib
from pathlib import Path

import pytest
import yaml

from scripts.djlint_no_inline_js import ALLOWED_FOLDERS, ALLOWLIST, CODE, check, find_inline_js

REPO = Path(__file__).resolve().parents[2]
TEMPLATES = sorted(path for folder in ("openlibrary/templates", "openlibrary/macros") for path in (REPO / folder).rglob("*.html.jinja"))


@pytest.mark.parametrize(
    "source",
    [
        '<script src="/static/build/js/all.js" type="module"></script>',
        "<script src=\"{{ static_url('x.js') }}\"></script>",
        '<script type="application/json" id="chart-data">{{ data | tojson }}</script>',
        '<script type="application/ld+json">{"@type": "Book"}</script>',
        "{# <script>alert(1)</script> onclick= #}",
        "{{ ex.example('Demo', code='<script>\\n  el.open = true;\\n</script>') }}",
        "{% set snippet = '<button onclick=\"x()\">' %}",
        '<a href="/books/OL1M" data-onclick="x">Book</a>',
        "<p>onclick=x() in text is fine</p>",
    ],
)
def test_allowed(source):
    assert find_inline_js(source) == []


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        ("<script>window.x = 1;</script>", "inline <script>"),
        ('<script type="module">import "./x.js";</script>', "inline <script>"),
        ("<script>window.cfg = {{ cfg | tojson }};</script>", "inline <script>"),
        ('<button onclick="go()">Go</button>', "onclick="),
        ('<img src="x.png" onerror="{{ handler }}">', "onerror="),
        ('<form onsubmit="return false"></form>', "onsubmit="),
        ('<a href="javascript:;">Close</a>', "javascript: URL in href="),
        ('<form action=" JavaScript:void(0)"></form>', "javascript: URL in action="),
        ('<a href="java&#x09;script:alert(1)">x</a>', "javascript: URL in href="),
        ('<a href="j&#10;avascript:alert(1)">x</a>', "javascript: URL in href="),
        ('<a href="&#1;javascript:alert(1)">x</a>', "javascript: URL in href="),
        ('<svg><a xlink:href="javascript:alert(1)">x</a></svg>', "javascript: URL in xlink:href="),
    ],
)
def test_forbidden(source, reason):
    [(_line, _column, message)] = find_inline_js(source)
    assert reason in message


def test_reports_position_after_jinja_comment():
    source = "{# a\nmultiline comment #}\n<div>\n  <script>x()</script>\n</div>"
    assert [(line, column) for line, column, _ in find_inline_js(source)] == [(4, 2)]


def test_allowlist_must_match_exact_count():
    path, (count, _reason) = next(iter(ALLOWLIST.items()))
    script = "<script>x()</script>\n"
    assert check(script * count, path) == []
    assert len(check(script * (count + 1), path)) == count + 1
    [(_line, _column, message)] = check(script * (count - 1), path)
    assert "remove it" in message or "set its count" in message


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda path: path.relative_to(REPO).as_posix())
def test_template_has_no_unlisted_inline_js(template):
    path = template.relative_to(REPO).as_posix()
    violations = check(template.read_text(encoding="utf-8"), path)
    assert violations == [], "\n".join(f"{path}:{line}:{column}: {reason}" for line, column, reason in violations)


def test_allowlist_only_names_existing_templates():
    assert [path for path in ALLOWLIST if not (REPO / path).is_file()] == []


@pytest.mark.parametrize("folder", ALLOWED_FOLDERS)
def test_allowed_folder_still_has_inline_js(folder):
    templates = [path for path in TEMPLATES if path.relative_to(REPO).as_posix().startswith(folder)]
    assert any(find_inline_js(path.read_text(encoding="utf-8")) for path in templates), f"No inline JS left in {folder}: remove it from ALLOWED_FOLDERS"


def test_allowed_folder_is_not_also_in_allowlist():
    assert [path for path in ALLOWLIST if path.startswith(tuple(ALLOWED_FOLDERS))] == []


def test_rule_cannot_be_switched_off_in_djlint_config():
    config = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["djlint"]
    assert CODE not in config.get("ignore", "")
    assert all(CODE not in rules for rules in config.get("per_file_ignores", {}).values())


def test_djlint_loads_the_rule():
    rules = yaml.safe_load((REPO / ".djlint_rules.yaml").read_text(encoding="utf-8"))
    assert {"name": CODE, "python_module": "scripts.djlint_no_inline_js"}.items() <= next(
        entry["rule"] for entry in rules if entry["rule"]["name"] == CODE
    ).items()
    config = yaml.safe_load((REPO / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    [hook] = [hook for repo in config["repos"] for hook in repo.get("hooks", []) if hook["id"] == "djlint-jinja"]
    assert hook["entry"].startswith("python -m djlint"), "The djlint console script cannot import scripts.djlint_no_inline_js"
