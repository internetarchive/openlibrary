# Scheduled jobs

Read this before writing a script that runs on a schedule, or changing one that does.

## Where they run

Scheduled jobs run as Kubernetes CronJobs, one per entry in the `openlibrary-jobs` Helm chart, which lives outside this repo. Each runs `python <script> <args>` from `/openlibrary` in the `olbase` image, so a new job needs an entry in that chart as well as its script here. Some older jobs still run from ol-home0's crontab through `scripts/cron_wrapper.py`.

A job can live anywhere: `scripts/`, `openlibrary/admin/stats.py` (store-counts) and `openlibrary/bookworm/cli.py` (bookworm-harvest) are all jobs.

## Settings

Jobs get their settings from `OL_*` env vars (`openlibrary/settings.py`), with no config file. Take the config path as an optional argument and pass it, possibly `None`, to `load_config()` or `setup_for_script()`.

A setting a job needs must be read through `get_settings()` (or `infogami.config`) when it's used. A module global set by a web.py plugin's `setup()` is never set in a job.

## Metrics

Wrap the job's work in `JobMetrics` (`openlibrary/utils/job_metrics.py`), named after the CronJob:

```python
def add_new_scans(date, metrics):
    ...
    metrics.inc("items", len(items))
    metrics.summary(date=date)


with JobMetrics("import-new-scans") as metrics:
    add_new_scans(args.date, metrics)
```

- `inc(name, n=1, **labels)` counts things the job processed; `set(name, value, **labels)` records a point-in-time value. They're pushed to VictoriaMetrics as `ol_job_count_total` and `ol_job_value`, every 30 s and when the block exits.
- Count as you go, not once at the end, so a long run shows its progress and a run that's killed keeps what it did.
- Keep labels few, with a small fixed set of values (a result, a feed, a shelf). Never an id, ISBN, key or date: each value makes a new series.
- Pass `metrics` down as a parameter rather than through a global.
- A job that runs as several processes, such as the steps of an Argo Workflow, pushes the same series from each of them. Start a counter that is only bumped at the end of a process with `inc(name, 0)`, so `increase()` sees each process as a restart instead of a larger total.
- `progress(done, total)` reports `done/total` as the step's progress when the job runs as an Argo Workflow, and does nothing otherwise. Call it as you go, like `inc`.
- Don't print your own `job_summary` line: the helper prints one from the same numbers on exit. Use `summary(**fields)` for a field that isn't a number, such as a date.
- Don't add statsd or Graphite calls. They're being retired, and the Kubernetes jobs have no statsd server.

Nothing is pushed unless `OL_JOB_METRICS_URL` is set, so jobs run as before in local dev and tests.

## Logs

Job logs go to VictoriaLogs. Log what a person would read: progress every few hundred items, warnings and errors. Don't log a line per item at INFO level.
