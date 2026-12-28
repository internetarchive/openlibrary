import asyncio

import pytest

from scripts.deployment import restart_servers


@pytest.fixture
def ssh(monkeypatch, tmp_path):
    """Put a fake ssh first in PATH. It runs the script with a fake docker, which logs each command and fails on ones with $DOCKER_FAILS_ON."""
    log = tmp_path / "log"
    fake = tmp_path / "ssh"
    fake.write_text(f"""#!/bin/bash
server=$1
cd() {{ :; }}
docker() {{ [ "$HOSTNAME" = "$server" ] || return 1; echo "$server: docker $*" >> {log}; [ -z "$DOCKER_FAILS_ON" ] || [[ "$*" != *"$DOCKER_FAILS_ON"* ]]; }}
eval "$2"
""")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    monkeypatch.setenv("SERVER_SUFFIX", ".test")
    monkeypatch.delenv("SERVERS", raising=False)
    return lambda: log.read_text().splitlines()


@pytest.mark.parametrize("command", [restart_servers.SSH, ("ssh",)], ids=["through bash", "directly, as on Windows"])
def test_pinned_services_are_checked_then_recreated(ssh, monkeypatch, command):
    monkeypatch.setattr(restart_servers, "SSH", command)
    monkeypatch.setenv("SERVERS", "ol-home0 ol-covers1")
    asyncio.run(restart_servers.main())
    assert sorted(ssh(), key=lambda line: line.startswith("ol-covers1")) == [
        "ol-home0.test: docker compose --profile ol-home0 up --no-deps -d",
        "ol-covers1.test: docker compose --profile ol-covers1 up --no-deps -d",
        "ol-covers1.test: docker compose --profile ol-covers1 run --rm --no-deps -T covers_nginx nginx -t",
        "ol-covers1.test: docker compose --profile ol-covers1 up -d --no-deps --force-recreate covers_nginx",
    ]


def test_a_failed_config_check_does_not_stop_the_other_services(ssh, monkeypatch):
    monkeypatch.setenv("DOCKER_FAILS_ON", "haproxy -c")
    with pytest.raises(SystemExit, match=r": web_haproxy on ol-www1\.test$"):
        asyncio.run(restart_servers.main())
    assert {line.split()[-1] for line in ssh() if "--force-recreate" in line} == {"web_nginx", "covers_nginx"}


def test_a_failed_restart_stops_only_that_server(ssh, monkeypatch):
    monkeypatch.setenv("DOCKER_FAILS_ON", "profile ol-www1 up --no-deps")
    with pytest.raises(SystemExit, match=r": containers on ol-www1\.test, web_haproxy on ol-www1\.test, web_nginx on ol-www1\.test$"):
        asyncio.run(restart_servers.main())
    assert [line.split()[-1] for line in ssh() if "--force-recreate" in line] == ["covers_nginx"]
