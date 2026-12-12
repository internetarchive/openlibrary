# ImportBot's worker

`scripts/import_worker.py` imports the import queue: the `import_item` rows with status `pending`, which batch uploads, harvesters and `add_new_scans` add. For each row it posts the record to the import API (`/api/import`, or `/api/import/ia` for an archive.org identifier) as ImportBot's account, and writes the answer back to the row. It does the job of `manage-imports.py import-all`, which it is to replace.

## How it works

One process runs `--concurrency` copies of one loop (8 by default). Each copy:

1. Claims the oldest pending row that no one else holds: `SELECT ... FOR UPDATE SKIP LOCKED`, in a transaction it keeps open (`openlibrary/core/import_queue.py`).
2. Posts it to the import API.
3. Writes the result (`created`, `modified`, `matched`, `found`, or `failed` with an error code) and commits, which lets go of the row.

The row lock is the claim, so there's no claim column to clean up:

- Copies in one process, or workers in several, never import the same row.
- A worker that crashes or is killed loses its connection, Postgres rolls its transaction back, and the rows it held are pending again. If the web app had finished importing one, importing it again answers `matched` or `found`, without a second edition. If the web app is still importing it when another worker takes the row, the two imports can race and make two editions; the same goes for a row given back after a timeout. Run one worker process, so only a kill leaves that window.
- Pausing a batch, by moving its rows out of `pending`, waits for the rows being imported, usually a few seconds, then the rest are skipped.

Finding the oldest pending row takes the `import_item_status_id` index on `(status, id)`: without it, Postgres walks past every row already imported, which took 145 ms a claim behind a million of them.

The import API reads `import_item` while a worker holds a row, which plain SELECTs can always do. It must never update a pending row: it would wait on the worker, which is waiting on it.

## Failures

| Answer | What the worker does |
|---|---|
| A result, or a 4xx with an `error_code` | Writes it; a failed row keeps its record, so it can be retried |
| 500, a timeout, or an unexpected error in the worker | The row may be the cause: tries it again after 10, 20, then 40 seconds, then writes `failed` with `internal-error` or `timeout` |
| Refused connection, 408, 429, 502, 503, 504 | Usually an outage: tries the row again, waiting twice as long each time up to 10 minutes, and writes `failed` only after 12 tries, about an hour. A row whose import kills the web worker gets a 502 every time, so it can't be retried forever |
| 401 or 403 | Logs in again (one loop does it for all), then stops with an error if the account is still refused |

When five imports of three or more different rows fail in a row, the import API looks down: every loop pauses for 30 seconds, then tries again, doubling the pause to at most 10 minutes while it stays down. A Retry-After header pauses them for as long as it asks. Failures during a pause don't count against rows, so an outage doesn't fail them.

Retry counts live in memory; a restart starts them afresh. A row waiting to be retried that's paused or imported elsewhere meanwhile is forgotten, so `--until-empty` still ends.

## Running it

```bash
scripts/import_worker.py [--config conf/openlibrary.yml] [--concurrency 8] [--until-empty] [--max-seconds N]
```

- Without `--until-empty` it runs until SIGTERM or SIGINT, looking at an empty queue every 30 seconds (`--poll-seconds`). On a signal it finishes the imports under way, which take at most two minutes, and exits; a second signal exits at once, and the rows it held stay pending. Give it a grace period over two minutes.
- `--until-empty` exits once nothing is pending, and `--max-seconds` stops it claiming rows after that long, for running it as a scheduled job.
- At startup it tries five times, five seconds apart, to log in, so a site that's restarting doesn't stop it.
- It imports into `servername` from the config, or `OL_SERVERNAME`. Its account comes from `OL_IMPORTBOT_USERNAME` and `OL_IMPORTBOT_PASSWORD`, then the `OPENLIBRARY_RCFILE` file, then, with `LOCAL_DEV` set, the dev admin account. The account must be a bot, an admin or in `/usergroup/api`.
- It holds one database connection per loop, plus one.

Locally, queue some rows and run it in the `web` container:

```bash
docker compose up -d web solr mockservices   # mockservices answers the login
docker compose exec -e LOCAL_DEV=true web python scripts/import_worker.py --config conf/openlibrary.yml --until-empty
```

## Metrics

It reports through `JobMetrics` as `importbot`: `items` by `status`, `retries` by `reason`, and `pending`, `oldest_pending_seconds` and `circuit_open`, which it updates every minute. A queue that's stuck shows as `oldest_pending_seconds` growing while `items` doesn't.

## Tests

`openlibrary/tests/core/test_import_queue.py` runs the claiming and whole worker runs against a real Postgres (`make test-py-integration`): concurrent workers, a dead worker's rows, pausing, retries, outages, expired sessions, stopping and `--max-seconds`. `scripts/tests/test_import_worker.py` covers the rest without a database.
