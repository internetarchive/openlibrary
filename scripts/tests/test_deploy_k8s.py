import pytest

from scripts.deployment import deploy_k8s

SHA = "0123456789abcdef0123456789abcdef01234567"
OLD = "f" * 40


def answer(sha: str, host: str = "ol-web-1") -> dict:
    return {"software_version": sha, "host": host}


@pytest.fixture(autouse=True)
def plain_output(monkeypatch):
    monkeypatch.setattr(deploy_k8s.sys.stdout, "isatty", lambda: False)


def poll(answers: list) -> tuple[bool, int]:
    """Whether the poll finished, and how many requests it took. `answers` ending early fails the test."""
    asked = []

    def fetch(url):
        asked.append(url)
        return answers[len(asked) - 1]

    return deploy_k8s.wait_for_rollout(SHA, fetch=fetch, sleep=lambda seconds: None), len(asked)


def test_continues_once_a_third_of_the_window_is_on_the_new_build():
    # Old pods answer with an HTML page, which fetch_status reports as None.
    answers = [None] * 20 + [answer(SHA, f"ol-web-{i}") for i in range(10)]

    assert poll(answers) == (True, 30)


def test_does_not_decide_on_a_partial_window():
    answers = [answer(SHA)] * 29

    with pytest.raises(IndexError):  # all 29 answers are new, yet it keeps polling for the 30th
        poll(answers)


def test_gives_up_when_only_old_builds_answer(monkeypatch):
    monkeypatch.setattr(deploy_k8s, "GIVE_UP_SECONDS", 0)

    assert poll([answer(OLD)] * 5) == (False, 0)


def test_counts_distinct_pods_and_ignores_old_builds():
    rollout = deploy_k8s.Rollout(SHA)
    for status in [answer(SHA, "a"), answer(SHA, "a"), answer(SHA, "b"), None, answer(OLD, "c")]:
        rollout.record(status)

    assert (rollout.requests, rollout.on_new, rollout.new_pods) == (5, 3, {"a", "b"})
