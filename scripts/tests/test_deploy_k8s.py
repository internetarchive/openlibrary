import http.client
import io
import subprocess
import urllib.error
from email.message import Message

import pytest

from scripts.deployment import deploy_k8s

SHA = "0123456789abcdef0123456789abcdef01234567"
OLD = "f" * 40


def answer(sha: str, host: str = "ol-web-1") -> dict:
    return {"software_version": sha, "host": host}


def poll(answers: list, monkeypatch) -> int:
    """Run the poll over `answers`, returning how many it asked for, or raising IndexError if it wanted more."""
    asked = []

    def fetch(url):
        asked.append(url)
        return answers[len(asked) - 1]

    monkeypatch.setattr(deploy_k8s, "fetch_status", fetch)
    monkeypatch.setattr(deploy_k8s, "POLL_SECONDS", 0)
    monkeypatch.setattr(deploy_k8s.sys.stdout, "isatty", lambda: False)
    deploy_k8s.wait_for_rollout(SHA)
    return len(asked)


def test_continues_once_enough_of_the_window_is_on_the_new_build(monkeypatch):
    # Old pods answer with an HTML page, which fetch_status reports as None.
    answers = [None] * 20 + [answer(SHA, f"ol-web-{i}") for i in range(10)]

    assert poll(answers, monkeypatch) == 30


def test_does_not_decide_on_a_partial_window(monkeypatch):
    with pytest.raises(IndexError):  # all 29 answers are new, yet it keeps polling for the 30th
        poll([answer(SHA)] * 29, monkeypatch)


def test_gives_up_when_only_old_builds_answer(monkeypatch, capsys):
    monkeypatch.setattr(deploy_k8s, "GIVE_UP_SECONDS", 0)

    assert poll([], monkeypatch) == 0
    assert "Fewer than 15%" in capsys.readouterr().out


def test_names_the_distinct_new_pods_it_saw(monkeypatch, capsys):
    answers = [answer(OLD, "c")] * 20 + [answer(SHA, "a"), answer(SHA, "a"), answer(SHA, "b")] + [answer(SHA, "b")] * 7

    poll(answers, monkeypatch)

    assert "new pods seen: 2" in capsys.readouterr().out


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


@pytest.mark.parametrize(
    "outcome",
    [
        urllib.error.HTTPError("u", 502, "bad gateway", Message(), None),
        urllib.error.URLError("connection refused"),
        TimeoutError(),
        http.client.IncompleteRead(b"{"),  # a pod shut down mid-response
        http.client.BadStatusLine("garbage"),
        Response(b"<!DOCTYPE html>"),  # old pods: HTTP 200 with an HTML page
        Response(b"[1, 2]"),  # JSON, but not an object
    ],
    ids=["502", "refused", "timeout", "cut-off", "bad-status", "html", "not-an-object"],
)
def test_fetch_status_is_none_for_anything_but_a_json_object(monkeypatch, outcome):
    def urlopen(request, timeout):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(deploy_k8s.urllib.request, "urlopen", urlopen)

    assert deploy_k8s.fetch_status("https://example.test/status.json") is None


def test_fetch_status_returns_the_json_object(monkeypatch):
    monkeypatch.setattr(deploy_k8s.urllib.request, "urlopen", lambda request, timeout: Response(b'{"software_version": "abc"}'))

    assert deploy_k8s.fetch_status("https://example.test/status.json") == {"software_version": "abc"}


def typed(text: str, monkeypatch) -> None:
    """Make the next ask() read `text` as the answer, through the real bash `read`."""
    real_run = subprocess.run
    monkeypatch.setattr(deploy_k8s.subprocess, "run", lambda *args, **kwargs: real_run(*args, input=text, **kwargs))


@pytest.mark.parametrize(
    ("answer", "default", "expected"),
    [("y\n", "n", True), ("Yes\n", "n", True), ("n\n", "y", False), ("\n", "y", True), ("\n", "n", False), ("", "y", True), ("", "n", False)],
)
def test_ask_reads_the_answer_and_falls_back_to_the_default(monkeypatch, answer, default, expected):
    typed(answer, monkeypatch)

    assert deploy_k8s.ask("Push? ", default) is expected


@pytest.mark.parametrize("default", ["y", "n"])
def test_ask_takes_the_default_without_asking_in_auto(monkeypatch, default):
    monkeypatch.setenv("AUTO", "1")
    typed("n\n" if default == "y" else "y\n", monkeypatch)

    assert deploy_k8s.ask("Push? ", default) is (default == "y")


@pytest.mark.parametrize("line", ['  tag: "840727834639"', "  tag: 840727834639"], ids=["quoted", "unquoted"])
def test_previous_tag_reads_the_pinned_tag(monkeypatch, tmp_path, line):
    (tmp_path / "application-manifests").mkdir()
    values = f"image:\n{line}\n"
    monkeypatch.setattr(deploy_k8s.subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 0, stdout=values))

    assert deploy_k8s.previous_tag(tmp_path) == "840727834639"
