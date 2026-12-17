from openlibrary.admin import stats


def test_backfill_days_dont_inherit_a_later_days_counts(monkeypatch):
    "A key that has no figure for a past day (a snapshot, or a failed query) must be absent there, not copied back."
    calls = iter([{"saves": 3, "initiative_open_gaps": 40}, {"saves": 2}, {"saves": 1}])
    stored = {}
    monkeypatch.setattr(stats, "connect_to_pg", lambda database=None: None)
    monkeypatch.setattr(stats, "setup_ol_config", lambda config: None)
    monkeypatch.setattr(stats, "run_gathering_functions", lambda *args, prefix, **kw: next(calls) if prefix == "admin_range__" else {})
    monkeypatch.setattr(stats, "store_data", lambda data, date: stored.setdefault(date, []).append(dict(data)))

    assert stats.main("ol.yml", ndays=3) == 0

    # Each date's last store is its range row; today's first store is the totals.
    today, *past = [docs[-1] for _date, docs in sorted(stored.items(), reverse=True)]
    assert today == {"saves": 3, "initiative_open_gaps": 40}
    assert past == [{"saves": 2}, {"saves": 1}]


def test_connect_to_pg_uses_infobase_settings_and_swaps_the_database(monkeypatch):
    "On Kubernetes the database settings come from OL_DB_* env vars, which load_config puts in web.config.db_parameters."
    connected = []
    monkeypatch.setattr(stats.web, "database", lambda **kw: connected.append(kw))
    infobase = {"dbn": "postgres", "db": "openlibrary", "user": "ol", "pw": "secret", "host": "db", "port": 6432}
    monkeypatch.setitem(stats.web.config, "db_parameters", infobase)

    stats.connect_to_pg()
    stats.connect_to_pg(stats.COVERSTORE_DATABASE)

    assert connected == [infobase, infobase | {"db": "coverstore"}]


def test_participation_scores_become_labelled_values():
    from openlibrary.admin import vitals
    from openlibrary.utils.job_metrics import JobMetrics

    metrics = JobMetrics("test")
    vitals.record_participation(
        {
            "star_ratings": 4,
            "distinct_star_ratings": 3,
            "list_counts": 2,
            "reading_logs": {"want_to_read": 7},
            "distinct_reading_logs": {"want_to_read": 5},
        },
        metrics,
    )

    assert metrics.render().splitlines() == [
        'ol_job_value{cronjob="test",name="participation",distinct="false",kind="star_ratings"} 4',
        'ol_job_value{cronjob="test",name="participation",distinct="true",kind="star_ratings"} 3',
        'ol_job_value{cronjob="test",name="participation",distinct="false",kind="lists"} 2',
        'ol_job_value{cronjob="test",name="participation",distinct="false",kind="reading_logs",shelf="want_to_read"} 7',
        'ol_job_value{cronjob="test",name="participation",distinct="true",kind="reading_logs",shelf="want_to_read"} 5',
    ]
