"""Tests for deploy.sh's nexus warm and server access check.

Each test sources deploy.sh's functions (everything above its CLI dispatch) with curl, jq
and ssh replaced by shell functions, so nothing touches the network or a server.
"""

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

DEPLOY_SH = Path("./scripts/deployment/deploy.sh")
OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64

PRELUDE = r"""
curl() { echo "$CURL_ANSWER"; }
jq() { echo "$JQ_ANSWER"; }
ssh() { echo "$1 $2" >> "$SSH_LOG"; }
source "$DEPLOY_FUNCS"
DEPLOY_DIR=$(mktemp -d)  # so an error exit cleans up this, not /tmp/openlibrary_deploy
SERVER_SUFFIX=.test
SERVERS="alpha beta"
"""

# Deployers run deploy.sh on macOS, whose /bin/bash is 3.2, so test with every bash here.
BASHES = sorted({os.path.realpath(p) for p in ("/bin/bash", shutil.which("bash")) if p and Path(p).exists()})


@pytest.fixture(scope="module")
def deploy_funcs(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("deploy") / "funcs.sh"
    path.write_text(DEPLOY_SH.read_text().split("# See deployment documentation")[0])
    return path


@pytest.fixture(params=BASHES)
def run(request, deploy_funcs: Path, tmp_path: Path):
    """Run `body` after PRELUDE; returns (exit status, output, the ssh calls made)."""
    ssh_log = tmp_path / "ssh.log"
    ssh_log.touch()

    def run(body: str, curl_answer: str = "{}", jq_answer: str = NEW) -> tuple[int, str, list[str]]:
        proc = subprocess.run(
            [request.param, "-c", PRELUDE + body],
            capture_output=True,
            text=True,
            check=False,
            env={
                **os.environ,
                "DEPLOY_FUNCS": str(deploy_funcs),
                "SSH_LOG": str(ssh_log),
                "CURL_ANSWER": curl_answer,
                "JQ_ANSWER": jq_answer,
            },
        )
        return proc.returncode, proc.stdout + proc.stderr, ssh_log.read_text().splitlines()

    return run


@pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")
def test_fetch_olbase_digest_picks_the_amd64_image(run):
    # As Docker Hub lists a two-architecture tag; arm64 isn't always last.
    tag = f'{{"digest": "sha256:{"c" * 64}", "images": [{{"architecture": "arm64", "digest": "{OLD}"}}, {{"architecture": "amd64", "digest": "{NEW}"}}]}}'
    rc, out, _ = run('unset -f jq; fetch_olbase_digest; echo "digest=$OLBASE_LATEST_DIGEST"', curl_answer=tag)
    assert rc == 0, out
    assert f"digest={NEW}" in out


def test_fetch_olbase_digest_rejects_a_bad_answer(run):
    rc, out, _ = run("fetch_olbase_digest || echo failed", jq_answer="")
    assert rc == 0, out
    assert "Couldn't get the digest of openlibrary/olbase:latest" in out
    assert "failed" in out


def test_deploy_images_rewarms_when_latest_moved_after_the_early_warm(run):
    rc, out, ssh_calls = run(
        f"""
        start_nexus_warm {OLD}
        start_nexus_warm {OLD}  # already pulling this digest: does nothing
        deploy_images
        """
    )
    assert rc == 0, out
    assert out.count("Warming the nexus cache") == 2, out
    assert "olbase:latest has changed since the nexus warm started" in out
    # The replaced warm may be killed before it gets as far as ssh, so only the last is certain.
    warms = [call for call in ssh_calls if call.startswith("alpha.test docker pull")]
    assert warms[-1] == f"alpha.test docker pull openlibrary/olbase@{NEW}"
    pulls = [call for call in ssh_calls if "docker build" in call]
    assert len(pulls) == 2
    assert all(NEW in call and OLD not in call for call in pulls)


def test_deploy_images_reuses_an_early_warm_of_the_same_digest(run):
    rc, out, ssh_calls = run(f"start_nexus_warm {NEW}; deploy_images")
    assert rc == 0, out
    assert [call for call in ssh_calls if call.startswith("alpha.test docker pull")] == [f"alpha.test docker pull openlibrary/olbase@{NEW}"]


def test_a_failed_warm_shows_its_output_and_can_be_retried(run):
    rc, out, ssh_calls = run(
        f"""
        ssh() {{ echo "$1 $2" >> "$SSH_LOG"; echo "the mirror broke"; return 1; }}
        start_nexus_warm {NEW}
        wait_nexus_warm || echo "warm failed"
        start_nexus_warm {NEW}
        wait_nexus_warm || true
        """
    )
    assert rc == 0, out
    assert "warm failed" in out
    assert "the mirror broke" in out
    assert len(ssh_calls) == 2


@pytest.mark.parametrize("ending", ["exit 1", "handle_exit"], ids=["exit", "ctrl-c"])
def test_any_exit_stops_the_warm(ending, run):
    rc, out, _ = run(
        f"""
        ssh() {{ echo started >> "$SSH_LOG"; exec sleep 30; }}
        start_nexus_warm {NEW} > /dev/null
        echo "pid=$NEXUS_WARM_PID file=$NEXUS_WARM_OUTPUT"
        # bash 3.2 can lose a kill sent while it's still starting the job, so let it start.
        until [ -s "$SSH_LOG" ]; do sleep 0.05; done
        sleep 0.3
        {ending}
        """
    )
    assert rc == 1, out
    pid, output_file = re.search(r"pid=(\d+) file=(\S+)", out).groups()
    for _ in range(30):
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail(f"the warm (pid {pid}) outlived the script")
    assert not Path(output_file).exists()


def test_check_server_access_reports_every_unreachable_server(run):
    rc, out, _ = run(
        """
        ssh() { case "$*" in *h1* | *h3*) return 255;; esac; }
        SERVERS="h1 h2 h3" check_server_access || echo "rc=$?"
        """
    )
    assert rc == 0, out
    assert "Could not access h1.test." in out
    assert "Could not access h3.test." in out
    assert "Could not access h2.test." not in out
    assert "rc=1" in out
