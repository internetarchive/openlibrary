"""djLint rule OL001: no inline JavaScript in Jinja templates.

Loaded through .djlint_rules.yaml. Behaviour belongs in a JS module under
openlibrary/plugins/openlibrary/js; data the page hands to that module belongs in a
<script type="application/json"> block.

Markup inside Jinja tags is not checked, so that demo strings such as code='<script>…</script>'
pass. The same blind spot means a script written as a string and output with | safe, or HTML
that comes from Python or the database, is not caught; only a Content-Security-Policy covers those.
"""

import re
from html.parser import HTMLParser
from pathlib import Path

CODE = "OL001"

JAVASCRIPT_LINK = 'href="javascript:;" placeholder link; make it a <button>.'

# Do not add entries to ALLOWED_FOLDERS or ALLOWLIST to make this check pass; this applies to
# people and AI coding agents alike. Fix the template instead: move the code into a JS module under
# openlibrary/plugins/openlibrary/js, pass server data in a <script type="application/json"> block,
# use a <button> instead of href="javascript:;", and attach listeners from JS instead of on*=
# attributes. Code that must run before first paint can go in a small synchronous <script src>.
# These lists are a backlog of templates written before the check existed and should only shrink.
# Adding to them needs a maintainer's explicit approval, and the PR description must say which entry
# was added and why no alternative works.

# Folders whose templates are not checked: folder -> reason.
ALLOWED_FOLDERS: dict[str, str] = {
    "openlibrary/templates/design/": "Design-system docs: live demos use inline scripts and handlers; move them to a JS module loaded on /design pages.",
}

# The only other place an inline-JS exception may live: path -> (exact number of violations, reason).
# A count that no longer matches is an error in either direction, so the list can only shrink.
ALLOWLIST: dict[str, tuple[int, str]] = {
    "openlibrary/macros/EditButtons.html.jinja": (1, JAVASCRIPT_LINK),
    "openlibrary/macros/PublishingHistory.html.jinja": (1, JAVASCRIPT_LINK),
    "openlibrary/templates/account/sidebar.html.jinja": (1, JAVASCRIPT_LINK),
    "openlibrary/templates/borrow/provider_popup_result.html.jinja": (1, "Borrow popup result script; not yet moved to a JS module."),
    "openlibrary/templates/home/browse_stacks.html.jinja": (1, "Not yet moved to a JS module."),
    "openlibrary/templates/interstitial.html.jinja": (1, "Not yet moved to a JS module."),
    "openlibrary/templates/native_dialog.html.jinja": (1, JAVASCRIPT_LINK),
    "openlibrary/templates/publishers/view.html.jinja": (1, JAVASCRIPT_LINK),
    "openlibrary/templates/reading_goals/reading_goal_progress.html.jinja": (1, JAVASCRIPT_LINK),
    "openlibrary/templates/search/work_search_facets.html.jinja": (2, JAVASCRIPT_LINK),
    "openlibrary/templates/shell/base.html.jinja": (1, "Adds the client-js class before first paint; the deferred bundle would be too late."),
    "openlibrary/templates/shell/head.html.jinja": (3, "OL_EXPERIMENTS, Matomo and OL_SENTRY bootstrap; move to JSON data blocks read by the bundle."),
    "openlibrary/templates/type/tag/form.html.jinja": (1, JAVASCRIPT_LINK),
    "openlibrary/templates/verify_human.html.jinja": (1, "Not yet moved to a JS module."),
}

DATA_SCRIPT_TYPES = {"application/json", "application/ld+json"}
URL_ATTRIBUTES = {"href", "src", "action", "formaction", "xlink:href"}
# Browsers drop leading control characters and spaces, and tabs and newlines anywhere, before
# reading a URL's scheme, so "java&#9;script:" still runs.
URL_IGNORED_CHARACTERS = re.compile(r"^[\x00-\x20]+|[\t\n\r]")

# Jinja comments, statements and expressions, including any markup inside their string
# literals (e.g. code='<script>…</script>' passed to a design-docs demo macro).
JINJA_SPAN = re.compile(r"\{#.*?#\}|\{%.*?%\}|\{\{.*?\}\}", re.DOTALL)


def _blank(match: re.Match) -> str:
    """Replace a span with spaces, keeping newlines so line and column numbers survive."""
    return re.sub(r"[^\n]", " ", match.group())


class _Finder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.violations: list[tuple[int, int, str]] = []

    def _add(self, reason: str) -> None:
        line, column = self.getpos()
        self.violations.append((line, column, reason))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        names = {name: (value or "") for name, value in attrs}
        if tag == "script" and "src" not in names and names.get("type", "").strip().lower() not in DATA_SCRIPT_TYPES:
            self._add('inline <script>: move it to a JS module, or pass data in a <script type="application/json"> block')
        for name, value in attrs:
            if name.startswith("on"):
                self._add(f"inline event handler {name}=: attach the listener from a JS module")
            elif name in URL_ATTRIBUTES and URL_IGNORED_CHARACTERS.sub("", value or "").lower().startswith("javascript:"):
                self._add(f"javascript: URL in {name}=: use a <button>, or a real URL with a listener from a JS module")

    handle_startendtag = handle_starttag


def find_inline_js(source: str) -> list[tuple[int, int, str]]:
    """Return (line, column, reason) for each piece of inline JavaScript in a Jinja template."""
    finder = _Finder()
    finder.feed(JINJA_SPAN.sub(_blank, source))
    finder.close()
    return finder.violations


NO_ALLOWLISTING = ". Fix the template; do not add it to the allowlist in scripts/djlint_no_inline_js.py."


def check(source: str, path: str) -> list[tuple[int, int, str]]:
    """Inline JS in a template at a repo-relative path, after applying the allowlist."""
    if path.startswith(tuple(ALLOWED_FOLDERS)):
        return []
    violations = [(line, column, reason + NO_ALLOWLISTING) for line, column, reason in find_inline_js(source)]
    if path not in ALLOWLIST:
        return violations
    allowed, _reason = ALLOWLIST[path]
    if len(violations) > allowed:
        return violations
    if len(violations) < allowed:
        what = f"set its count to {len(violations)}" if violations else "remove it"
        return [(1, 0, f"{len(violations)} inline JS left, {allowed} allowlisted: {what} in ALLOWLIST in scripts/djlint_no_inline_js.py")]
    return []


def run(rule: dict, config, html: str, filepath: str, line_ends, **kwargs) -> list[dict[str, str]]:
    """djLint python_module entry point."""
    try:
        path = Path(filepath).resolve().relative_to(Path(config.project_root).resolve()).as_posix()
    except ValueError:
        path = filepath
    return [{"code": CODE, "line": f"{line}:{column}", "match": "", "message": reason} for line, column, reason in check(html, path)]
