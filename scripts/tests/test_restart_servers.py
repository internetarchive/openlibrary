import pytest

from scripts.deployment import restart_servers


@pytest.fixture
def ssh(monkeypatch, tmp_path):
    """Put a fake ssh first in PATH. It logs each server and docker compose command, and fails on commands with $SSH_FAILS_ON."""
    log = tmp_path / "log"
    fake = tmp_path / "ssh"
    fake.write_text(f"""#!/bin/bash
echo "$2" | grep "docker compose" | sed "s/^ */$1: /" >> {log}
[ -z "$SSH_FAILS_ON" ] || ! echo "$2" | grep -q "$SSH_FAILS_ON"
""")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    monkeypatch.setenv("SERVER_SUFFIX", ".test")
    monkeypatch.delenv("SERVERS", raising=False)
    return lambda: log.read_text().splitlines()


def test_pinned_services_are_checked_then_recreated(ssh, monkeypatch):
    monkeypatch.setenv("SERVERS", "ol-home0 ol-covers1")
    restart_servers.main()
    assert ssh() == [
        "ol-home0.test: docker compose --profile ol-home0 up --no-deps -d",
        "ol-covers1.test: docker compose --profile ol-covers1 up --no-deps -d",
        "ol-covers1.test: docker compose --profile ol-covers1 run --rm --no-deps -T covers_nginx nginx -t",
        "ol-covers1.test: docker compose --profile ol-covers1 up -d --no-deps --force-recreate covers_nginx",
    ]


def test_a_failed_config_check_does_not_stop_the_other_services(ssh, monkeypatch):
    monkeypatch.setenv("SSH_FAILS_ON", "haproxy -c")
    with pytest.raises(SystemExit, match=r"web_haproxy on ol-www1\.test$"):
        restart_servers.main()
    assert sum("force-recreate web_nginx" in line or "force-recreate covers_nginx" in line for line in ssh()) == 2


def test_a_failed_restart_stops_there(ssh, monkeypatch):
    monkeypatch.setenv("SSH_FAILS_ON", "profile ol-www1 up --no-deps")
    with pytest.raises(SystemExit, match=r"Restarting ol-www1\.test failed"):
        restart_servers.main()
    assert not any(line.startswith("ol-covers1") for line in ssh())
