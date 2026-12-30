# Serving HTML pages from FastAPI

How to move a web.py page to FastAPI. The page is a Jinja template wrapped in the shared site shell (header, footer, head) from `openlibrary/core/shell/`, which renders the same on both servers. The reference port is `/advancedsearch`: the route, its query model and its nav dependency are at the end of `openlibrary/fastapi/search.py`, and its tests are in `openlibrary/tests/fastapi/test_advancedsearch.py`. Copy those.

For Jinja syntax and Templetor→Jinja conversion, see [`docs/wiki/developers/frontend/jinja.md`](/developers/frontend/jinja.md).

## The rule: only the route touches the request

`web.ctx` and infogami's `context` are thread-locals that FastAPI never resets. A sync route's worker thread keeps whatever the last request on it left, and async routes share the event loop thread's. Read either from a FastAPI request and one user's path, flash message or cookie can end up in another user's page.

So only the route (and `SitePageRoute`, for the shell) sees the request. The route declares typed inputs, FastAPI builds them, and everything below gets plain values: no `Request`, no `web.ctx`, no `web.input()`, and no Templetor request globals (`ctx`, `query_param`, `changequery`) in the template.

## A port changes nothing the user can see

The FastAPI page must be semantically identical to the web.py page it replaces: the same text, links, attributes, form fields, title and status codes, for every query. Jinja may encode some characters differently (`&#34;` where Templetor wrote `&quot;`) and indent differently. Those differences are fine. Anything else is a change.

Before you delete the Templetor template, compare your page with the page from master for the same queries, including empty, bad and escaped input. An easy way: save the HTML that each version returns for your main inputs, and ask an AI to check that each pair is semantically identical.

If you also fix something (an accessibility fix, a security fix, a bug), put it in its own commit, and say in the pull request what changed, why, and what it gains.

## The shape of a page route

```python
pages = APIRouter(route_class=SitePageRoute)  # once per router module, next to its JSON `router`


@pages.get("/advancedsearch")
async def advancedsearch(form: Annotated[AdvancedSearchForm, Query()], nav: SearchNavDep) -> SitePage:
    body = render_jinja_template("search/advancedsearch.html.jinja", form=form, nav=nav)
    return SitePage(body, page=PageMeta(title=_("Advanced Search")))
```

A route returns its body as a `SitePage`, and `SitePageRoute` (`openlibrary/fastapi/shared/site_page.py`) wraps it in the shell, as infogami's `layout_processor` does on web.py. The route never sees the shell's inputs. For every route on the router, `SitePageRoute` also:

- fails open on an unverifiable `vf`/session cookie, as web.py's `CookieValidationProcessor` does for every page: a signature-verified session overrides a stale `vf`, and a cookie that can't be verified with no valid session is cleared host-only and the request is 303-redirected to `/verify_human` (recoverable) rather than hard-403'd. nginx only challenges suspicious requests that carry no cookies, so without this a bot skips the challenge by sending any cookie;
- loads the logged-in user for the shell after the route runs, only if it returned a `SitePage`: a redirect or an error costs no lookup. If the route took `CurrentUserDep`, the shell reuses that user;
- builds the shell's request values (`ShellRequest`) from the request;
- expires the flash cookie once its messages are shown;
- adds the headers and cookies set on FastAPI's injected `Response` (a `response: Response` argument, in the route or a dependency) to whatever the route returns. FastAPI itself drops them when a route returns a response, as page routes do. A header the returned response sets wins, but all cookies are sent and `Vary` values are merged. A status code set on the injected `Response` is ignored, as in FastAPI; pass it to `SitePage`;
- answers HEAD as well as GET, as web.py does;
- leaves the route out of the OpenAPI schema.

Other responses (a redirect, an error) pass through unchanged. A route that can return either a page or a redirect is annotated `-> Response`. A `SitePage` returned from a route on a plain `APIRouter` raises instead of being served without the shell. Include the `pages` router in the HTML pages block at the end of `_include_routers` in `openlibrary/asgi_app.py`.

There is no page-body helper: the route passes its typed inputs straight to `render_jinja_template`, per the jinja guide's "do not make a thin Python wrapper".

Each argument has one job:

| Argument | What it is | Who reads it |
|---|---|---|
| `form` | Pydantic model of the page's query params | the page template |
| `nav` | A small frozen dataclass built from the request by a dependency | a shared partial (the search tabs) |

## Steps

1. **Convert the template to Jinja.** Put a comment at the top naming the values it takes (`{# Takes `form` (AdvancedSearchForm) and `nav` (SearchNav) #}`). Shared partials take one object, like `SearchNavigation.html.jinja` takes `nav`. A Templetor page that still includes the partial passes a dict with the same keys.
   - **Convert what the template includes, too.** Templetor subtemplates and macros (`render_template(...)`, `macros.X`) read request state through `web.ctx` and `ctx`. For example, `lists/preview.html` reads `ctx.user`, and `datestr` reads `web.ctx.lang`. Under FastAPI those values belong to another request, or don't exist. Convert each one to Jinja first, in its own commit, or compute its values in the route. Don't call `render_templetor_template` or a Templetor macro from a FastAPI page, and don't patch `web.ctx` or legacy helpers to make one work.
   - **Convert a shared macro once, and have the old one call the new one.** Don't pass Templetor macros into a Jinja template as values. Write the Jinja version next to the old one (`macros/OlPagination.html.jinja`), and turn the Templetor macro's body into one call to it: `$:render_jinja_template("OlPagination.html.jinja", page=page, total_pages=total_pages, size=size)`. Every existing Templetor caller keeps working, and you don't have to update them all in the same PR.
   - **While both versions exist, the `.html.jinja` one is the template.** `macros/EditButtons.html` and `macros/EditButtons.html.jinja` coexist only while Templetor callers are being phased out: the Jinja file holds the markup, and the Templetor file is a one-call adapter that maps its old arguments. So change the Jinja file and never the wrapper, or the next conversion silently drops your change; for example a Jinja page includes `EditButtons.html.jinja` directly, not the wrapper. Don't add a third copy. When the last Templetor caller converts, delete the Templetor file in the same change, so the pair can't drift and the eventual cleanup is a plain delete.

2. **Declare query params as a Pydantic model**: `Annotated[Model, Query()]`. Defaults, normalisation and fallbacks (like `subject_facet` filling `subject`) go in the model's validators. Don't hand-parse `request.query_params`. Unknown params are ignored, and a repeated scalar param keeps its last value, as `web.input()` does (declare `list[str]` for params that repeat on purpose, like `author_key`). If the page has a JSON twin (`/search` and `/search.json`), share the fields and their normalisation with the JSON endpoint through a base model, but keep that base lenient, and let the JSON model narrow it in a subclass.
   - The JSON models reject requests the HTML page has to render: `/search.json?q=x` and `/search.json?q=tolkien&has_fulltext=yes` are 422s, but web.py's `/search` renders both.
   - Lenient means plain `str` fields and no rejecting validators in the base. The strictness lives in types as well as validators: `PublicQueryOptions` (`fastapi/search.py`) has a `q` validator (`validate_search_json_query`: not too short, not just "the") and `Literal["true", "false"]` fields, so it can't be the base as it is. The JSON subclass narrows the types (`int`, `Literal`) and adds the validators.
   - Decide what the page does with input it can't use (`page=abc`): fall back to a default and render, or render an error page. web.py's `/search?page=abc` is a 500 today; don't copy that.

3. **Put any other request-derived value in a dependency.** Write a frozen dataclass with a `from_request(request)` classmethod and expose it as an `XxxDep = Annotated[Xxx, Depends(Xxx.from_request)]` alias (see `SearchNav`). Use this for anything a template needs beyond the query fields, such as the current path. Shared ones go in `openlibrary/fastapi/shared/dependencies.py`. A link to the same page with some query fields changed (filters, sorting, a reset page) comes from the query model instead: derive it from `PageQuery` and call `form.href(...)`.

4. **Return `SitePage(body, page=PageMeta(...))`.** `PageMeta` carries what Templetor pages set with `$var`/`$putctx`: title, CSS file, body classes and attributes, links, meta tags. Always pass a title; without one it's the URL path, as on web.py. The shell escapes the title, `bodyattrs`, `links` and `metatags`, so a book title or a URL can go in as it is. Wrap HTML you built yourself (a `<link>`, a `<meta>`) in `markupsafe.Markup`, and build it with `Markup(...).format(...)`, which escapes what goes into it. web.py's values come through as `Markup`, because Templetor escaped them already.

5. **Take `CurrentUserDep` if the page needs the user.** It's the logged-in user (a `ShellUser`: key, join date, librarian flags), or `None` for a visitor, looked up once per request and shared with the shell. Don't call `get_current_user()` from `openlibrary.accounts`, which makes a second lookup and blocks the event loop in an `async` route. `fastapi/auth.py`'s `require_authenticated_user` and `LibrarianDep` are a separate check for now; merging them with `CurrentUserDep` is planned (RAY-89).

6. **Use `async def` unless the body blocks.** The user lookup isn't the route's concern: `SitePageRoute` and `CurrentUserDep` run it in a worker thread, skip it for a visitor with no session, and the shell itself does no I/O. So a route whose body is pure (like `/advancedsearch`) or awaits async calls is `async def`. A route that calls blocking code (`site.get()`, sync `db`, `requests`) is `def`, so FastAPI runs it in a worker thread; the ContextVars that `asgi_app.py`'s middleware sets (`site`, `req_context`) are copied into it.

   The user lookup is sync for now (see the TODO on `load_shell_user` in `openlibrary/core/shell/user.py`). Once it reads infobase through `openlibrary/core/infobase_async.py`, it's awaited and logged-in users' page requests need no worker thread either.

7. **Check everything the gateway will send to FastAPI.** Production routes by method and path. FastAPI has no fallback to web.py there (dev and testing do). Compare against web.py directly (`http://web:8080` in dev) before you route it:
   - **Every method you move.** For a page with a form, check where its POST goes. If only GET and HEAD move, keep the web.py POST and test that the form still works.
   - **Every format, chosen by `Accept` header or suffix.** infogami picks the response format on the same path (`find_encoding` in `vendor/infogami/infogami/utils/app.py`): `Accept: application/json` on `/works/OL1W` returns JSON, not HTML, and so do `.json`, `.rdf`, `.yml`, `.opds` and `.marcxml` suffixes (registered in `openlibrary/plugins/openlibrary/code.py`). API clients depend on these. A FastAPI route that only renders HTML would break every one of them.
   - **Every infogami view, chosen by `?m=`.** These are `delegate.mode` classes: `edit`, `history`, `diff`, `permission`, `backlinks`, `review`, `approve`, `revert`, `change_cover`, and the `rdf`, `opds`, `marcxml` and `yml` formats (`vendor/infogami/infogami/core/code.py`, `vendor/infogami/infogami/plugins/`, `openlibrary/plugins/upstream/code.py`, `openlibrary/plugins/openlibrary/code.py`). Old revisions are `?v=N`. These also combine with `Accept`: `?m=history` with `Accept: application/json` returns JSON.
   - **Every URL shape.** Work, edition and author pages redirect to a slug URL (`/works/OL1W` → `/works/OL1W/Title`), so the route must take `{id}/{slug}` too, and keep the redirects. The same applies to a trailing slash (`/advancedsearch/` redirects today).
   - **Every processor exemption.** Some web.py processors skip some paths. For example, web.py doesn't run the human-cookie check on `/verify_human`. `SitePageRoute` must skip the same paths. If web.py has a helper for a check (such as `is_safe_redirect`), call that helper instead of writing a second one.

8. **Delete the web.py handler in the same pull request.** Production takes the path from the generated route list, which ships with the app (`conf/k8s/fastapi-routes.yaml`, `conf/haproxy/fastapi-routes-*.txt`; see #14384). The deploy that ships the FastAPI route also points the gateway at it, so from then on web.py never receives the path and its handler is dead code. Delete the handler, its Templetor template, and anything only they used (sync wrappers, imports, `setup()` calls) in this change; don't leave them for a later sweep. If only some methods move (a page's GET, with its form's POST staying on web.py), delete only those methods.

   Before you delete it, check what else web.py answered under that handler: `/advancedsearch` also serves `/advancedsearch.json` (the HTML page) and redirects `/advancedsearch/`. Those 404 once the handler is gone, unless the FastAPI route answers them (see step 7).

## Compare the page with web.py's

`scripts/page_snapshots.py` checks that the FastAPI page matches the one web.py served. It saves each page's normalized HTML, its accessibility tree and a full-page screenshot, then diffs two sets. The diff ignores whitespace, attribute order, asset hashes, the deploy's commit and the per-environment parts of the shell. Snapshot on master first, where FastAPI's dev server proxies the path to web.py, then on your branch:

```bash
git switch master          # restart the stack
uv run scripts/page_snapshots.py capture --label before /your/path '/your/path?q=dune'
git switch your-branch     # restart the stack
uv run scripts/page_snapshots.py capture --label after /your/path '/your/path?q=dune'
uv run scripts/page_snapshots.py compare before after
```

`compare` prints ✓ or ✗ per path, then "N of M pages differ", and exits 1 if any page differs or was captured under only one label. A page differs if its status, redirects, HTML, accessibility tree or screenshot changed. A page that is a 404 on both sides matches but is flagged: check the path. For each ✗, read `.page-snapshots/compare-before-vs-after/<path>.diff` (the HTML), `<path>.aria.diff` (the accessibility tree) and `<path>.png` (both screenshots, with the changed regions boxed), and fix the page or explain the difference in the pull request. `summary.md` is the table for the Testing section, `summary.json` has the same numbers for a script, and `report.html` has a slider over each pair of screenshots.

- Only GET requests are compared. Check forms and other POSTs by hand.
- For a page that needs a login, pass the session cookie: `--cookie "session=..."` (see "Testing Authenticated Endpoints with curl" in `AGENTS.md` for getting one).
- Pass `--structure-only` to `compare` for pages whose text changes on every load, such as random authors: it compares tags, ids and classes only. Run without it first, so you see the real text differences.
- Pass `--hide '<css selector>'` to both captures to drop something else that loads at random from the screenshots.
- Screenshot changes thinner than 3 pixels are ignored as anti-aliasing, so a 1-2px border change shows only in the HTML diff.
- The same commands compare testing with production: capture with `--base https://openlibrary.org` and with `--base https://testing.openlibrary.org` (add `--cookie "testing_access_key=..."` off the VPN).

## Tests to copy

`openlibrary/tests/fastapi/test_advancedsearch.py` has the two tests that every port needs. Its third, `test_webpy_handler_renders_the_fastapi_body`, compares the page with web.py's handler; a port that deletes the handler has nothing to compare against, so skip it and compare with `scripts/page_snapshots.py` instead. The fixtures they use are in `openlibrary/tests/fastapi/conftest.py`:

- `site_page_app(*routers)` builds an app with your page router, logged in as the `x-user` header's user and with no infobase.
- `webpy_leftovers` fills `web.ctx` and infogami's `context` with another request's state, every value containing `LEFTOVER`.
- `fetch_concurrently(app, requests)` sends requests at once, so they interleave.

The two tests:

- **Isolation.** Run interleaved requests with `webpy_leftovers` set, and check each page shows only its own query and never `LEFTOVER`. This proves the page body reads nothing from the thread-locals. Don't stub any part of the page body here, or the test can't see what it reads. The shell's own isolation (user, flash messages, language) is tested once, in `openlibrary/tests/fastapi/test_site_page.py`.
- **Inputs.** Escaping, fallbacks, repeated and unknown params.

## Pull requests

- Port one path per pull request. Name it "Serve /path from FastAPI".
- Write "Closes #N" when the pull request moves the whole path, and "Part of #N" when the issue covers several paths.
- In the Testing section, paste the `summary.md` from `scripts/page_snapshots.py`, attach the image for any page that changed, and explain each difference.
- Put each fix in its own commit, and explain it in the description (see [A port changes nothing the user can see](#a-port-changes-nothing-the-user-can-see)).
- Keep it in draft until it's ready for review.
- After you merge master, regenerate `messages.pot`.
- If your PR adds, moves or removes a route (any new path or method FastAPI serves), commit the regenerated route lists: `conf/k8s/fastapi-routes.yaml` for Kubernetes and `conf/haproxy/fastapi-routes-*.txt` for the production HAProxy. `openlibrary/tests/fastapi/test_fastapi_routes.py` fails while they are stale and prints the command to run. See #14384.

## Use what exists

Before writing a helper, check this table and search the code for one that does the job. A second copy, or a hand-rolled version of something FastAPI or Pydantic does, is a review finding that blocks merging.

| Need | Use |
|---|---|
| The logged-in user, or `None` for a visitor | `CurrentUserDep` (`shared/site_page.py`) |
| A page only for logged-in users: send visitors to log in and back | `LoginOrRedirectDep` (`fastapi/auth.py`) |
| Librarian flags | `ShellUser.is_librarian` (librarian or higher) and `ShellUser.is_super_librarian` (super-librarian or admin) |
| A JSON endpoint for librarians: 401 without a session, 403 for others | `LibrarianDep` (`fastapi/auth.py`) |
| Query parameters: types, ranges, allowed values | An `Annotated[Model, Query()]` model with `Field(ge=...)` and `Literal[...]`; FastAPI answers bad input with a 422 |
| A JSON body | A Pydantic model; for one endpoint with several kinds of body, a discriminated union (`Field(discriminator=...)`) |
| Links to the same page with some query fields changed | The query model's `href()`, from `PageQuery` (`shared/utils.py`) |
| A request-derived value for the template | A frozen dataclass with `from_request` and an `XxxDep` alias (step 3) |
| Flash messages | `set_flash_cookie` / `set_flash_cookies` (`shared/utils.py`) |

## Where code goes

| What | Where |
|---|---|
| Route, query model, page dependencies | The domain's `pages` router in `openlibrary/fastapi/` (search pages: `fastapi/search.py`) |
| Dependencies shared across routers | `openlibrary/fastapi/shared/dependencies.py` |
| `SitePage`, `SitePageRoute`, `CurrentUserDep` | `openlibrary/fastapi/shared/site_page.py` |
| Site shell (`ShellRequest`, `PageMeta`, `ShellUser`, layout builders) | `openlibrary/core/shell/` |
| Templates | `openlibrary/templates/` and `openlibrary/macros/`, as `*.html.jinja` |
