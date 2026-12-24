# Caching slow data

Read this before caching something slow or unreliable, such as a heavy Solr query or a call to another service, in FastAPI code. It covers `openlibrary/core/async_cache.py`, which wraps the [cashews](https://github.com/Krukov/cashews) library.

## The pattern

Use this when the value is slow to get, the source can fail, and an old value is better than none:

```python
@async_cache.cache.early(ttl="30d", early_ttl="1d", condition=NOT_NONE)
@async_cache.cache.rate_limit(limit=1, period="5m", action=lambda: None)
async def get_language_summary() -> dict | None:
    try:
        return await ask_solr()
    except Exception:
        logger.exception("Could not count the languages")
        return None
```

- **`early`** holds the last good value in Valkey, shared by every process and kept across deploys. After `early_ttl` the value is due for a refresh, but it is still served until `ttl`.
- **`condition=NOT_NONE`** stops `None` from replacing the good value.
- **`rate_limit`** lets one process ask the source every 5 minutes. Everyone else gets what `action` returns, `None`, at once. This covers an empty cache, and leaves a failing source alone between tries.

`get_language_summary` in `openlibrary/plugins/worksearch/languages.py` is a complete example.

## What each request gets

```mermaid
flowchart TD
    request([Request for the language counts]) --> cached{Counts in Valkey?}
    cached -- "Under a day old" --> fresh([Serve them])
    cached -- "1 to 30 days old" --> old([Serve the old ones now])
    old -. "In the background" .-> refreshing{Already being refreshed?}
    refreshing -- Yes --> nothing([Do nothing])
    refreshing -- No --> limit{Solr asked in the last 5 minutes?}
    cached -- "None" --> limit
    limit -- No --> solr[Ask Solr]
    limit -- Yes --> none([Return None. Old counts, if any, stay in Valkey])
    solr -- Fails --> none
    solr -- Works --> save([Save in Valkey for 30 days, and serve])
```

| Cached value | What happens |
|---|---|
| Newer than `early_ttl` | Served from Valkey. |
| Older than `early_ttl` | Everyone gets the old value at once. One request starts one refresh in the background. If it fails, the next try is 5 to 10 minutes later. |
| None | One process asks the source, and the requests already in that process wait for it. Everyone else gets `None` at once until the answer is saved. If it fails, everyone gets `None` until the next try, 5 to 10 minutes later. |

## Until the first value is in Valkey

**Most requests get `None` until the first answer is saved**, so the caller must have something to show without it: leave that part of the page out, or raise `SolrUnavailableError` for a 503.

This happens on the first deploy, when you change the function's name or key, after Valkey is emptied, and when nobody asked for the value for the whole `ttl`. It doesn't happen on ordinary deploys.

If the process doing the first lookup dies, the next try is 5 to 10 minutes later too.

## Never use `lock=True` on a cached function

With `lock=True`, requests wait for the lock with no time limit, even when a value is cached. A process that dies holding it leaves it behind for the whole `ttl`. That took most of the site down for 11 minutes ([#15497](https://github.com/internetarchive/openlibrary/pull/15497)).

`rate_limit` and `early`'s own lock are safe because nothing waits for them. A request that is turned away returns what it has. If a process dies during a refresh, the next refresh is up to `early_ttl` late.

## When a lock is right

A lock is for work that must not happen twice, where there is no old value to show instead:

- **Writing to our database**: use a unique key with `ON CONFLICT`, or a Postgres lock such as `pg_advisory_xact_lock`, which is released when the transaction ends. `openlibrary/core/bookshelves.py` has both.
- **Work across several systems**: use `async_cache.cache.lock()` around the code that does it. Logging in does this, because it checks with archive.org and then may create the patron's account.

For `cache.lock()`:

- Lock one patron or one book, never something every request shares.
- Keep `expire` short, but longer than the work takes. If it runs out, a second request gets in, so the lock makes duplicates rare, not impossible.
- Check again once you have the lock, in case the request before you did the work.
- Waiting has no time limit of its own. Limit the wait, but not the work:

```python
async with asyncio.timeout(10) as waiting, async_cache.cache.lock(f"thing:{thing_id}", expire=60, check_interval=0.1):
    waiting.reschedule(None)  # We have the lock, so stop the clock
    ...
```

## Choosing the times

- **`early_ttl`**: how old the value may normally get. Prefer long: a daily refresh is plenty for counts that barely change.
- **`ttl`**: how long an outage of the source visitors shouldn't notice. Make it much longer than `early_ttl`.
- **`period`**: how long to leave a failing source alone. The first request turned away restarts it, so the real gap is up to twice as long. Make it longer than the call can take, or a second process starts before the first is done, and shorter than `early_ttl`, or it blocks the next refresh.
- **The call's own timeout**: how long the few requests that do wait can be held up.

## Variations

- **The source rarely fails, or is cheap to retry**: use `early` alone and let the function raise. Exceptions aren't cached, so while the source is down and a refresh is due, requests keep retrying it. When nothing is cached, every process asks the source at once and every request waits.
- **Read on nearly every page view**: add `@async_cache.local_cache.early(...)` on top to skip the trip to Valkey, as the home page does. Don't add it just in case Valkey goes down.

## Rules

- The arguments are part of the key. Anything the value depends on, such as the reader's language, must be an argument. Better still, cache the data for every language and pick one afterwards.
- If the function takes arguments, `action` must accept them: `action=lambda *args, **kwargs: None`. Each set of arguments has its own limit.
- Cached values outlive a deploy. If you change a value's shape, change the function's name, which means starting from an empty cache.
- Don't cache half an answer. If one of several calls fails, return `None`.
