from openlibrary.admin import stats


def test_backfill_days_dont_inherit_a_later_days_counts(monkeypatch):
    "A key that has no figure for a past day (a snapshot, or a failed query) must be absent there, not copied back."
    calls = iter([{"saves": 3, "initiative_open_gaps": 40}, {"saves": 2}, {"saves": 1}])
    stored = {}
    monkeypatch.setattr(stats, "connect_to_pg", lambda config: None)
    monkeypatch.setattr(stats, "setup_ol_config", lambda config: None)
    monkeypatch.setattr(stats, "run_gathering_functions", lambda *args, prefix, **kw: next(calls) if prefix == "admin_range__" else {})
    monkeypatch.setattr(stats, "store_data", lambda data, date: stored.setdefault(date, []).append(dict(data)))

    assert stats.main("ib.yml", "ol.yml", "cs.yml", ndays=3) == 0

    # Each date's last store is its range row; today's first store is the totals.
    today, *past = [docs[-1] for _date, docs in sorted(stored.items(), reverse=True)]
    assert today == {"saves": 3, "initiative_open_gaps": 40}
    assert past == [{"saves": 2}, {"saves": 1}]


def test_connect_to_pg_passes_port_and_password(monkeypatch, tmp_path):
    "Both key styles in the production configs (infobase.yml and coverstore.yml) keep host, port and password."
    connected = []
    monkeypatch.setattr(stats.web, "database", lambda **kw: connected.append(kw))
    infobase_yml = tmp_path / "infobase.yml"
    infobase_yml.write_text("db_parameters:\n  engine: postgres\n  host: db\n  database: openlibrary\n  username: ol\n  password: secret\n  port: 6432\n")
    coverstore_yml = tmp_path / "coverstore.yml"
    coverstore_yml.write_text("db_parameters:\n  dbn: postgres\n  host: db\n  db: coverstore\n  user: ol\n  pw: secret\n  port: 6432\n")

    stats.connect_to_pg(str(infobase_yml))
    stats.connect_to_pg(str(coverstore_yml))

    assert connected == [
        {"dbn": "postgres", "db": "openlibrary", "user": "ol", "pw": "secret", "host": "db", "port": 6432},
        {"dbn": "postgres", "db": "coverstore", "user": "ol", "pw": "secret", "host": "db", "port": 6432},
    ]


def test_connect_to_pg_takes_what_the_file_leaves_out_from_infobase(monkeypatch, tmp_path):
    "On Kubernetes the database settings come from OL_DB_* env vars, which load_config puts in web.config.db_parameters."
    connected = []
    monkeypatch.setattr(stats.web, "database", lambda **kw: connected.append(kw))
    infobase = {"dbn": "postgres", "db": "openlibrary", "user": "ol", "pw": "secret", "host": "db", "port": 6432}
    monkeypatch.setitem(stats.web.config, "db_parameters", infobase)
    empty_yml = tmp_path / "openlibrary.yml"
    empty_yml.write_text("{}\n")
    coverstore_yml = tmp_path / "coverstore.yml"
    coverstore_yml.write_text("db_parameters:\n  database: coverstore\n")

    stats.connect_to_pg(str(empty_yml))
    stats.connect_to_pg(str(coverstore_yml))

    assert connected == [infobase, infobase | {"db": "coverstore"}]


def test_write_to_statsd_without_a_server_sends_nothing(monkeypatch):
    from openlibrary.admin import vitals

    monkeypatch.setattr(vitals, "create_stats_client", lambda: False)
    vitals.write_to_statsd({"star_ratings": 1})
