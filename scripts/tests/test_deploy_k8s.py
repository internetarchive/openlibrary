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


def test_continues_once_a_third_of_the_window_is_on_the_new_build(monkeypatch):
    # Old pods answer with an HTML page, which fetch_status reports as None.
    answers = [None] * 20 + [answer(SHA, f"ol-web-{i}") for i in range(10)]

    assert poll(answers, monkeypatch) == 30


def test_does_not_decide_on_a_partial_window(monkeypatch):
    with pytest.raises(IndexError):  # all 29 answers are new, yet it keeps polling for the 30th
        poll([answer(SHA)] * 29, monkeypatch)


def test_gives_up_when_only_old_builds_answer(monkeypatch, capsys):
    monkeypatch.setattr(deploy_k8s, "GIVE_UP_SECONDS", 0)

    assert poll([], monkeypatch) == 0
    assert "Fewer than 33%" in capsys.readouterr().out


def test_names_the_distinct_new_pods_it_saw(monkeypatch, capsys):
    answers = [answer(OLD, "c")] * 20 + [answer(SHA, "a"), answer(SHA, "a"), answer(SHA, "b")] + [answer(SHA, "b")] * 7

    poll(answers, monkeypatch)

    assert "new pods seen: 2" in capsys.readouterr().out
