# Retention Score dashboard (daily)

> **Status:** `draft` — not yet imported into `grafana.us.archive.org`; the Graphite root path is unverified (see [Metric root](#metric-root)).
> **Sources:** `openlibrary/core/retention.py` (`retention_gauges`, `PATRON_CLASSES`, `COHORTS`), `openlibrary/core/matomo.py`, `scripts/gather_retention_scores.py`; issue #12365, PR #13213.

[`retention-dashboard.json`](retention-dashboard.json) is an importable Grafana dashboard for the
daily [Retention Score](core-vitals.md#4-retention-score). It plots the gauges the nightly job
writes and nothing else: 42 site-wide, plus 5 per feature (see [Feature drill-down](#feature-drill-down)). Every panel's description states the formula it shows.

The nightly job is `scripts/gather_retention_scores.py <config> --daily --statsd`, run after 01:00
UTC. It scores the previous UTC day from Matomo and writes one value per gauge.

---

## Panels

All series are `summarize(…, '1d', 'last')` and then `timeShift(…, '+1d')`. A day's gauges reach
statsd at about 01:xx UTC the following morning, so the shift plots each value on the day it
scores. The current day is therefore always empty. Nothing uses `keepLastValue`, so a missed night
shows as a gap rather than a repeated value.

| Row | Panel | Answers |
|---|---|---|
| Yesterday at a glance | Retention Score, Score per active patron, Active patrons | Yesterday's values. Patrons are deduplicated across cohorts, so R per patron is not the mean of the class values. |
| Yesterday at a glance | Score vs same day last week | `100 × (R(d) / R(d−7) − 1)`. Compares the same weekday, so the weekly cycle cancels. |
| Trend | Retention Score per day, with 7-day average | The north-star series. Read the mean, not single days. |
| Where the score comes from | Weighted points by patron type | `w_τ × points_τ` per class, from `class.<τ>.points.daily.total` with `scale()` by the weights in `PATRON_CLASSES` (0.01, 0.2, 0.5, 1.0). Each band equals the script's `contribution` field, and the stack height equals R_total. |
| Where the score comes from | Share of the score by patron type | Which class drives the score. |
| Where the score comes from | Active patrons by type (Pτ), Points per patron by type (Eτ) | Whether a class moved because more patrons showed up (P) or because each one did more (E). P is on a log scale because `visitor` runs 25–50× the other classes. |
| By account age | Active patrons by account age | Ladder order: visitor → d0 → d1+ → d7+ → d14+ → d30+ → d90+. The buckets are discrete: d1+ means 1–6 days since registration. |
| By account age | Active patrons per day of account age | Cohort patrons divided by bucket width (1, 6, 7, 16 and 60 days; d90+ is open-ended and left out). This gives the ladder a retention-curve shape. The d0 → d7+ step is the D0→D7 drop, seen as a snapshot. |
| By account age | Points per patron by account age | Whether patrons who stay also do more. |
| Data quality | Did the nightly job run? | 1 if the job wrote a new `total_score.daily` value that day, otherwise 0 (`changed(keepLastValue(…))` summed per day). **Check this first**: a dead job can look like a flat or falling score. The first day in the range always reads 0. |
| Data quality | Matomo fetch cut short | Red if it is non-zero. The job refuses to record a truncated day (`main()` exits), so in practice a truncated night shows up as a 0 on Liveness, not as a 1 here. |
| Data quality | Logged-in share of patrons | `(P_total − P_visitor) / P_total`. Near zero means the cohort dimension stopped arriving. That is the bug that once understated R_total 5.85×. |
| Data quality | Visits with no account-age tag (%), and its change vs last week | Turns yellow at 5% of patrons and red at 10%, and red when the share rises by 2 points or more within a week. Patrons stand in for visits, which are not emitted, so the share is overstated rather than understated. |
| Data quality | Data-quality counters (raw) | `missing_dimension`, `unknown_cohort`, `unidentified_patrons`, `dropped_no_timestamp`, `started_before_window`, `truncated`. `started_before_window` is non-zero every night (visits that cross midnight) and is not a loss. |
| Feature drill-down (collapsed) | Patrons who used it, score per patron vs all patrons, returning share, share of the score, and their daily trends | How patrons who use one feature (the readable-only toggle, the search modal, …) compare with everyone else. See [Feature drill-down](#feature-drill-down). |
| Hourly context (collapsed) | Daily score vs sum of hourly scores; Retention Score per hour | R_total is linear in points, so hourly values add up. Their sum normally sits slightly below the daily value, because each hour is scored while its visits are still running. A large gap means missed hourly runs. The panels are empty if the hourly job isn't scheduled. |

The seven `cohort.<c>.points.daily.total` gauges are not plotted. They exist so that class
boundaries can be re-cut exactly from history.

---

## Feature drill-down

Features whose use is tracked as Matomo events (`trackEvent()` or `data-ol-link-track`) are scored
from the same visits the nightly job already pages, so they cost no extra Matomo requests. Each
entry in `FEATURES` (`openlibrary/core/retention.py`) lists the `(eventCategory, eventAction)` pairs
that count as using it; an action of `None` matches the whole category. For example
`readable_only_toggle` is `SearchFilter|Availability{On,Off}` and `ResultsFilter|Availability{On,Off}`.

Per feature, per day, under `feature.<slug>.`:

| Gauge | Meaning |
|---|---|
| `events.daily.total` | Matching events, not deduplicated |
| `patrons.daily.total` | Unique patrons with a matching event in a visit that started that day |
| `score.daily` | Σ w_τ × points over those visits: the part of R_total earned in visits that used the feature |
| `per_patron.daily` | `score / patrons`, comparable with the site-wide `per_patron.daily` |
| `returning_share.daily` | Share of its patrons in the `returning` or `retained` class |

Unused features are written as 0, so every feature stays listed and a drop to exactly 0 reads as a
tracking break rather than a series that stopped.

**Using it.** Pick one or more features in the **Feature (graphs in the bottom row)** dropdown at the top (or *All*), then
expand the **Feature drill-down** row at the bottom. The dropdown only lists metric names from
Graphite. Nothing in the row is queried while it is collapsed, so the rest of the dashboard loads
no feature data.

**Adding a feature.** Add an entry to `FEATURES` with a `[a-z0-9_]` slug. It appears in the
dropdown after the next nightly run; the dashboard needs no change. Leave impressions (events fired
because something was shown, like `CheckInPrompt|Shown`) out of `events`.

To see the same numbers without Grafana, run the script with `--verbose`; it prints a feature table.

---

## Cost and load

**Zero load on the Open Library database, Postgres, Solr, or the web tier.** The two halves of the
pipeline touch none of them:

- **The job** reads Matomo's Reporting API (`matomo.archive.org`) and writes UDP to statsd.
  `openlibrary/core/retention.py` imports nothing from Open Library except the Matomo client, and
  `test_retention.py::TestImportIndependence` fails if that changes. It makes no request to
  openlibrary.org, and the Matomo data it reads is collected by the tracking already on every page.
- **The dashboard** reads the Graphite render API only. It adds no endpoint and no query.

What it does cost:

| Where | Per night | Notes |
|---|---|---|
| Matomo Live API | ~100 pages | `Live.getLastVisitsDetails`, 500 visits per page, ~50k visits per day. The date range is `(day−1, day+1)`, trimmed by `minTimestamp`, so a run pages one day plus the ~hour of the next day that has elapsed. The range ends on the scored window's end date, so re-scoring an older day pages about two days (~200 pages), not every day since. Capped at 1000 pages and 1800 s. |
| statsd | 42 + 5 per feature (137 with the 19 in `FEATURES`) | One UDP datagram each. Feature gauges are daily only. |
| Graphite | 137 series | Fixed-size whisper files. Their size comes from `storage-schemas.conf` in the private ops repo, not from the job, and they do not grow over time. If the hourly job is also scheduled, that adds another 42 series. |
| Grafana | ~30 distinct series per load | Graphite render requests only. The liveness panel reads the raw-resolution series for the range. |

---

## Import

1. In Grafana → Dashboards → New → Import, upload `docs/analytics/retention-dashboard.json`.
2. Pick the Graphite data source for the `datasource` variable.
3. In the Graphite metric browser, find `total_score.daily` and set the **Metric root** textbox to
   its parent path (see below). Save the dashboard so the value persists.
4. Check that the Liveness panel shows 1s for recent days before reading anything else.

### Metric root

The job writes gauge names that already start with `stats.`, such as
`stats.ol.retention.total_score.daily`. The default root is **`stats.gauges.stats.ol.retention`**,
which assumes etsy statsd's legacy namespace, where gauges land under `stats.gauges.`. The evidence
in this repo is indirect:

- the counter `ol.loans.bookreader` (`plugins/upstream/borrow.py`) is read back as
  `stats.ol.loans.bookreader` (`core/admin.py`, `fastapi/cdn.py`), so counters get `stats.`;
- the timer `ol.pageload.all` is read back as `stats.timers.ol.pageload.all.mean`
  (`plugins/admin/graphs.py`), so timers get `stats.timers.`;
- no gauge is read back anywhere in the repo, so the `stats.gauges.` prefix is inferred from statsd's
  defaults, not observed.

The statsd server config lives in the ops repo. **Verify the root before trusting the dashboard.** If
the root is wrong, every panel reads "No data". That failure is loud, at least.

Whether statsd resends gauges every flush (`deleteGauges: false`) or only once is also unverified.
The dashboard works either way: `'1d', 'last'` picks the night's value in both cases, and Liveness
uses `keepLastValue` so `changed()` still sees each new write.

---

## Impact on retention work

- **Daily is the unit for DAU-style retention.** A patron active in five hours is one patron for the
  day, so daily unique patrons can't be summed from hourly gauges. Before this series existed,
  P_τ, E_τ and R per patron had no daily value. Points and R_total do sum from hours, but only
  approximately (see the hourly row).
- **Days can be re-run.** The day window is fixed, so a failed night can be re-scored (`--date`)
  instead of left as a permanent gap. See the limits below for what that does and doesn't recover.
- **The cohort ladder is the D0→D7 diagnosis.** All seven cohorts are emitted, so the d0 → d1+ → d7+
  step is plotted daily, with engagement next to it. That shows whether a drop is fewer new patrons,
  fewer returning ones, or the same patrons doing less.
- **Silent breaks are visible.** Every past bug in this pipeline presented as a plausible, smaller
  number. The liveness, logged-in share, and missing_dimension panels make the known failure shapes
  turn red instead of flatlining.
- **Retention Score (#11956).** This dashboard gives R_total its daily trend line and per-class
  breakdown, which is what the score is judged on over the year.
- **Participation.** The dashboard does not show Participation. Participation scores come from the
  Open Library database through the `store-counts` cron and `JobMetrics`, not Graphite, so they
  cannot be overlaid here. What this adds is the upstream signal: Participation depends on patrons
  returning first ([2026 priority](core-vitals.md#2026-priority-retention--participation-not-content-value-growth)),
  and the returning and retained P_τ series measure the pool that Participation draws from.

---

## Known limits

- **Snapshot, not cohort.** The ladder shows who was active by account age on a day. It does not
  follow one registration cohort over time. That needs Matomo `setUserId` for logged-in patrons, which
  is not wired.
- **No bot exclusion.** `visitor` traffic is unfiltered. At weight 0.01 it still contributes on the
  order of the whole `registrant` class.
- **Three schema events score 0.** `search_inside` (75), `list_create` (50) and `star_rating` (20)
  have no working Matomo source (`UNTRACKED_EVENTS`).
- **No per-event series.** Per-event counts and points are in the script's `--verbose`/`--json`
  output but are not sent to statsd, so the dashboard can't explain R_total by event. Adding them
  would mean new gauges in `retention_gauges()`. Features are the exception: see below.
- **Feature lift is correlation.** Engaged patrons find more features, so a feature's patrons score
  above average whether or not the feature caused it. Compare a feature with itself over time, or
  before and after a change, rather than with other features.
- **Backfilled days are print-only.** statsd stamps a gauge on arrival, so `--statsd` refuses any day
  except the latest complete one. A re-run of an older day fills the record in the script's output,
  not the Graphite gap.
- **Re-runs match closely, not exactly.** A day counts as settled one hour after midnight
  (`DAY_SETTLE`), but a visit still active at 00:30 can keep growing. A later re-run can come out
  slightly higher.
- **Day boundary is UTC.** The time zone of the Matomo site only affects which pages are fetched,
  not which day a visit is scored in.
