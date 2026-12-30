# AGENTS.md

> **Canonical guide:** [`docs/ai-coding-guide.md`](/docs/ai-coding-guide.md) — read that file for full architecture, templates, data-model, and file-location details.

## Quick Reference

**Stack:** Python 3.14 / web.py (Infogami) + FastAPI · Templetor (legacy) / **Jinja2 (preferred for new code)** templates · Native JavaScript, Vue 3, Lit · Vite · Solr 10

> 📖 **Guides:** [`docs/i18n/i18n.md`](/docs/i18n/i18n.md) — i18n best practices for Templetor, Jinja, and client-side strings. [`docs/frontend/design.md`](/docs/frontend/design.md) — read before touching `static/css/`, templates, macros, or `openlibrary/components/`; [`docs/frontend/web-components.md`](/docs/frontend/web-components.md) — also read before touching `openlibrary/components/lit/`. [`docs/ai-coding-guide.md`](/docs/ai-coding-guide.md) — full architecture and data-model. [`docs/core/database.md`](/docs/core/database.md) — read before writing SQL or touching the DB models. [`docs/core/fastapi-pages.md`](/docs/core/fastapi-pages.md) — read before moving an HTML page from web.py to FastAPI. [`docs/core/caching.md`](/docs/core/caching.md) — read before caching a slow or unreliable call. [`docs/core/scheduled-jobs.md`](/docs/core/scheduled-jobs.md) — read before writing or changing a script that runs on a schedule (cron job). [`docs/wiki/developers/frontend/jinja.md`](/developers/frontend/jinja.md) — Jinja template conventions and Templetor→Jinja conversion.

> 🏗️ **FastAPI:** When working on FastAPI endpoints, always load the [FastAPI skill](https://raw.githubusercontent.com/fastapi/fastapi/refs/heads/master/fastapi/.agents/skills/fastapi/SKILL.md) and follow the existing patterns in the codebase. Don't invent new architectural patterns — match what's already there.
>
> 📄 **Jinja:** When touching Jinja files (`*.html.jinja`) — creating, editing, or converting from Templetor — read [`docs/wiki/developers/frontend/jinja.md`](/developers/frontend/jinja.md) first for syntax, conventions, and known conversion pitfalls. `docs/wiki/` is a separate repo (not a submodule), cloned automatically on container startup by `docker/ol-home-start.sh`. If it's missing (e.g. working outside Docker), clone it:
> ```bash
> git clone https://github.com/internetarchive/openlibrary.wiki.git docs/wiki
> ```
> (Inside the Docker container the same command runs with `/openlibrary/docs/wiki` — see `docker/ol-home-start.sh`.)
>
> 🗄️ **Databases:** New DB code goes through the async psycopg3 pool in `openlibrary/core/async_db.py`. Single-statement helpers (`execute`, `fetch_all`, `fetch_one`, `fetch_val`) run one query each; `async with connection()` wraps multi-statement transactions. Legacy sync code keeps `openlibrary/core/db.py` (Ruff `TID251` bans it; never add a `# noqa: TID251` or new sync queries); sync web.py callers reach async model methods via `async_bridge.run` (`_sync` suffix). Reference migration: `openlibrary/core/yearly_reading_goals.py` + `openlibrary/plugins/upstream/yearly_reading_goals.py`. Full guide: [`docs/core/database.md`](/docs/core/database.md).

**Dev setup:** `make git && docker compose up` → http://localhost:8080

**Python dependencies:** `pyproject.toml`, locked in `uv.lock`. Change them with `uv add "<package>==<version>"` and commit both files.

### Key Commands

**Before committing**, run pre-commit on your changed files (requires Python 3.14 on host — `brew install python@3.14`):

```bash
pre-commit run --files <file1> <file2> ...
```

Every hook passes on the host, `mypy` and `generate-pot` included — pre-commit builds an isolated environment per hook, so none of them need Docker. Run `make git` first, though. Both of those hooks read `infogami`, a symlink into the `vendor/infogami` submodule, so while that submodule is unchecked out they fail with `Cannot read file 'infogami'` and `ModuleNotFoundError: No module named 'infogami'`. Everything must pass. Common auto-fixes that pre-commit applies and you should do yourself first:

- **Double quotes** — use `"string"` not `'string'` in all new Python code (the Ruff formatter enforces this)
- **Import order** — imports must be sorted: stdlib → third-party (alphabetical within each group) → local (ruff isort enforces this)
- **No trailing whitespace** on any line
- **Single newline at EOF** — no blank lines at end of file
- **Walrus operator** — prefer `if x := expr:` over `x = expr` / `if x:` (auto-walrus enforces this)
- **Line length** — max 162 chars

The following commands should be run inside docker (with `docker compose run --rm home <command>`). The exception is `test-py-uv`, which runs faster outside Docker using `uv`:

```bash
make test-py-uv             # Python tests (preferred — runs outside Docker with uv)
make test-py                # Python tests

# Run a subset of Python tests by specifying a path:
make test-py-uv PYTEST_ARGS="openlibrary/tests/fastapi/"
# Or directly: uv run pytest openlibrary/tests/fastapi/

npm run test:js             # JS tests
npm run test:js:browser     # JS component tests in real Chromium (browser mode)
make lint                   # Python lint (ruff)
npm run lint                # JS + CSS lint
npm run lint-fix            # Auto-fix JS/CSS
npm run watch               # Dev mode with hot reload
```

**End-to-end tests** run on the host, not in Docker — Playwright drives a real
browser against the dev stack:

```bash
make e2e-up      # stack, assets, Solr index, browser — once per session
make test-e2e    # run the specs; PLAYWRIGHT_ARGS="search --headed" to narrow
```

`make e2e-up` rebuilds `static/build` from your working tree. Without it the
browser loads the bundles baked into the image from master, so a spec covering
your own JS passes without running your code. See `tests/e2e/README.md`.

### Code Style

- **Python:** Ruff for linting and `ruff format` for formatting, line length 162, double quotes
- **Type checking:** ty (`uv run ty check`, or `ty server` in your editor) covers `openlibrary/fastapi/`, `openlibrary/tests/fastapi/`, `openlibrary/contribute/`, `openlibrary/plugins/books/{dynlinks,readlinks}.py`, `asgi_app.py` and `scripts/` (run `uv sync --group scripts` first). mypy checks the rest, and `scripts/` too.
- **Lint suppressions:** scope them to one line with `# noqa: <CODE>`; never add a file, or a code, to `per-file-ignores` in `pyproject.toml`
- **JS:** oxlint + oxfmt (ESLint for Vue files only), single quotes, no jQuery in new code
- **CSS:** Stylelint — no hex/named colors, use variables
- **i18n (Internationalization):** Do not split sentences into separate translatable strings/fragments with HTML links. Instead, use single, unified translatable strings with Python formatting placeholders (e.g. `%(link_start)s` / `%(link_end)s`) so translators can position links according to the target language's grammatical structure.
- **Strings rendered in the browser (Lit, Vue, plain JS):** call `_()` / `ngettext()` from `openlibrary/plugins/openlibrary/js/i18n.js` with the English. Don't add new `data-i18n` attributes, `label-*` translation props or Python-built string dicts for a component; those are an older pattern. See [`docs/i18n/i18n.md`](/docs/i18n/i18n.md).
- **Branches:** `{issue-number}/{type}/{slug}`
- **Reuse before you write:** before adding a helper, validator, auth check, redirect or link builder, search for one that already exists, and use what FastAPI and Pydantic provide (`Field`, `Literal`, request models) instead of hand-rolling it. For FastAPI, see "Use what exists" in [`docs/core/fastapi-pages.md`](/docs/core/fastapi-pages.md). The review bot blocks second copies.

### Code Comments

Write comments for someone reading the code as it is now, with no access to the issue, the PR or your session.

- Default to no comment. Add one only when it tells the reader something the code can't: why it's done this way, a constraint or invariant, a workaround, or a consequence that lives elsewhere. Before adding one, name the mistake it prevents.
- Don't restate the code, or repeat what a well-named function already says. `# Set a one-minute timeout` above `timeout=60` adds nothing. If the code needs narrating to be followed, rename things or split the function instead.
- Describe the code, not its history. No "now uses", "changed to", "previously", "fixed the bug where" or "as discussed". That belongs in the commit message and PR description.
- Keep length proportional to the complexity. Most comments are one short line. Longer is fine for a hard algorithm, a regex or a subtle race. If a workaround needs a paragraph of justification, fix the code.
- Don't address the reviewer, the user or the next agent. No section banners, no commented-out code.
- Doc comments (JSDoc with types, `:param name:` docstrings) say what a value means, not how the function works inside.
- Keep existing comments unless your change makes them wrong, and then fix them.
- Before finishing, reread every comment you added as a new contributor would, and delete the ones that break these rules.

### Picking Up an Issue

Agents opening PRs follow [`CONTRIBUTING.md`](CONTRIBUTING.md) like everyone else: read it before starting work on an issue, including the `Good First Issue` rules (the bot closes PRs from authors who haven't commented on the issue).

### Entry Points

| What | Where |
|---|---|
| App entry | `openlibrary/code.py` |
| FastAPI | `openlibrary/asgi_app.py` |
| Route handlers | `openlibrary/plugins/*/code.py` (legacy web.py) · **FastAPI routers** (preferred): `openlibrary/fastapi/*.py` |
| Templates | `openlibrary/templates/` |
| JS source | `openlibrary/plugins/openlibrary/js/` |
| CSS source | `static/css/` |
| DB access | **Async pool (new code):** `openlibrary/core/async_db.py` · Legacy sync: `openlibrary/core/db.py` |

### Testing Authenticated Endpoints with curl

The dev environment has a pre-configured test user:

| Property | Value |
|----------|-------|
| Username | `openlibrary` |
| Password | `openlibrary` |
| Key | `/people/openlibrary` |

1. **Login to get a session cookie:**
```bash
curl -s -c /tmp/cookies.txt -X POST "http://localhost:8080/account/login.json" \
  -H "Content-Type: application/json" \
  -d '{"username":"openlibrary","password":"openlibrary"}'

# View the cookie file
cat /tmp/cookies.txt
# Example output:
# # Netscape HTTP Cookie File
# localhost  FALSE   /       FALSE   0       session /people/openlibrary,2026-01-18T17:25:46,7897f\$841a3bd2f8e9a5ca46f505fa557d57bd
```

2. **Use the session cookie in subsequent requests:**
```bash
# Just use -b to send the cookie automatically (no manual extraction needed)
curl -X POST "http://localhost:8080/people/openlibrary/lists/OL1L/delete.json" -b /tmp/cookies.txt
curl "http://localhost:8080/people/openlibrary/lists/OL1L.json" -b /tmp/cookies.txt
```

**Note:** Sessions expire — always login fresh before testing. In local dev, FastAPI serves on port 8080 and proxies unmatched requests to web.py; both share the same auth system.

### FastAPI and web.py Interaction

Open Library runs two web servers:
- **FastAPI** — primary entry point in local dev (port 8080); unmatched requests proxy to web.py via `openlibrary/fastapi/proxy.py`. All new endpoints go here.
- **web.py** — **Legacy** (web.py / Infogami) — no new endpoints here, use FastAPI. In local dev it is reached through the FastAPI fallback proxy; in production/staging it is still the front door on port 8080 (FastAPI on 18080).

When testing:
- Both servers share the same database
- Session cookies work on both (same auth system)
- FastAPI uses ContextVars (`site.get()`) instead of `web.ctx.site`

Key files for context management:
- `openlibrary/utils/request_context.py` — Contains `site` ContextVar and other request context.
- `openlibrary/plugins/openlibrary/code.py` — Sets up context vars in request processor
