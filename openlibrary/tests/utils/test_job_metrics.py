import signal
from unittest.mock import patch

import httpx2
import pytest

from openlibrary.settings import Settings
from openlibrary.utils.job_metrics import JobMetrics

URL = "http://vm.test/api/v1/import/prometheus"


@pytest.fixture
def with_url(monkeypatch):
    monkeypatch.setattr("openlibrary.settings._settings", Settings(job_metrics_url=URL))


@pytest.fixture
def without_url(monkeypatch):
    monkeypatch.setattr("openlibrary.settings._settings", Settings())


def make() -> JobMetrics:
    return JobMetrics("my-job", push_interval=3600)


def test_render_and_escape():
    m = make()
    m.inc("records", 6125)
    m.inc("lookups", result="miss")
    m.inc("lookups", result="miss")
    m.set("participation", 1234, shelf='want "to"\\read\n')
    assert m.render().splitlines() == [
        'ol_job_count_total{cronjob="my-job",name="records"} 6125',
        'ol_job_count_total{cronjob="my-job",name="lookups",result="miss"} 2',
        'ol_job_value{cronjob="my-job",name="participation",shelf="want \\"to\\"\\\\read\\n"} 1234',
    ]


@pytest.mark.parametrize("settings", [Settings(), None], ids=["url_unset", "settings_not_loaded"])
def test_no_push_without_url(monkeypatch, settings):
    monkeypatch.setattr("openlibrary.settings._settings", settings)
    with patch("httpx2.post") as post, make() as m:
        m.inc("records")
    post.assert_not_called()


def test_exit_pushes_rendered_body(with_url):
    with patch("httpx2.post") as post, make() as m:
        m.inc("records", 3)
    post.assert_called_once()
    assert post.call_args.args == (URL,)
    assert post.call_args.kwargs["content"] == b'ol_job_count_total{cronjob="my-job",name="records"} 3\n'
    assert post.call_args.kwargs["trust_env"] is False


def test_periodic_push(with_url):
    with patch("httpx2.post") as post:
        m = JobMetrics("my-job", push_interval=0.01)
        with m:
            m.inc("records")
            for _ in range(200):
                if post.call_count >= 2:
                    break
                m._stop.wait(0.01)
        assert post.call_count >= 2


def test_failed_push_warns_once_and_does_not_raise(with_url, caplog):
    with patch("httpx2.post", side_effect=httpx2.ConnectError("boom")), make() as m:
        m.inc("records")
        m.push()
    assert [r.levelname for r in caplog.records].count("WARNING") == 1


def test_summary_line(without_url, capsys):
    with make() as m:
        m.inc("records", 5)
        m.inc("lookups", result="miss")
        m.inc("lookups", 12, result="hit")
        m.set("promise_items", 2)
        m.summary(date="2026-12-10")
    assert capsys.readouterr().out == "job_summary job=my-job records=5 lookups_miss=1 lookups_hit=12 promise_items=2 date=2026-12-10\n"


def test_exception_propagates_after_final_push_and_summary(with_url, capsys):
    with patch("httpx2.post") as post, pytest.raises(RuntimeError, match="fail"), make() as m:  # noqa: PT012
        m.inc("records")
        raise RuntimeError("fail")
    post.assert_called_once()
    assert "job_summary job=my-job records=1" in capsys.readouterr().out


def test_sigterm_exits_with_143_and_restores_handler(without_url):
    previous = signal.getsignal(signal.SIGTERM)
    with pytest.raises(SystemExit) as e, make():
        signal.raise_signal(signal.SIGTERM)
    assert e.value.code == 143
    assert signal.getsignal(signal.SIGTERM) is previous


def test_progress_writes_the_argo_progress_file(monkeypatch, tmp_path):
    progress_file = tmp_path / "progress"
    monkeypatch.setenv("ARGO_PROGRESS_FILE", str(progress_file))
    m = make()
    m.progress(3, 10)
    m.progress(4, 10)
    assert progress_file.read_text() == "4/10"


def test_progress_does_nothing_outside_a_workflow(monkeypatch, tmp_path):
    monkeypatch.delenv("ARGO_PROGRESS_FILE", raising=False)
    monkeypatch.chdir(tmp_path)
    make().progress(1, 2)
    assert list(tmp_path.iterdir()) == []


def test_progress_survives_an_unwritable_file(monkeypatch, tmp_path):
    monkeypatch.setenv("ARGO_PROGRESS_FILE", str(tmp_path / "missing" / "progress"))
    make().progress(1, 2)


def test_timed_sets_seconds_only_when_the_block_finishes():
    m = make()
    with patch("openlibrary.utils.job_metrics.time.monotonic", side_effect=[10.0, 12.34]), m.timed("seconds", step="read"):
        pass
    with pytest.raises(RuntimeError), m.timed("seconds", step="write"):
        raise RuntimeError
    assert m.render() == 'ol_job_value{cronjob="my-job",name="seconds",step="read"} 2.3\n'
