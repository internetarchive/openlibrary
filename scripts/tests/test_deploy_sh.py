"""Tests for deploy.sh's nexus warm and server access check.

Each test sources deploy.sh's functions (everything above its CLI dispatch) with gh, curl,
jq and ssh replaced by shell functions, so nothing touches the network or a server.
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
# How the warm calls ssh: no background ssh may stop to prompt.
WARM = "-o BatchMode=yes alpha.test docker pull openlibrary/olbase@"

PRELUDE = r"""
gh() { return 1; }  # as if not logged in, so github_api uses curl
curl() { echo "$CURL_ANSWER"; }
jq() { cat > /dev/null; echo "$JQ_ANSWER"; }
ssh() { echo "$*" >> "$SSH_LOG"; }
source "$DEPLOY_FUNCS"
DEPLOY_DIR=$(mktemp -d)  # so an error exit cleans up this, not /tmp/openlibrary_deploy
SERVER_SUFFIX=.test
SERVERS="alpha beta"
"""

# Deployers run deploy.sh on macOS, whose /bin/bash is 3.2, so test with every bash here.
BASHES = sorted({os.path.realpath(p) for p in ("/bin/bash", shutil.which("bash")) if p and Path(p).exists()})


def assert_exits_soon(pid: int) -> None:
    for _ in range(30):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    pytest.fail(f"the warm (pid {pid}) outlived the script")


@pytest.fixture(scope="module")
def deploy_funcs(tmp_path_factory) -> Path:
    # Without the CLI dispatch, which with no arguments runs the wizard (git checkout, pull...).
    functions, dispatch, _ = DEPLOY_SH.read_text().partition("# See deployment documentation")
    assert dispatch, "deploy.sh's CLI dispatch no longer starts with the comment this splits on"
    path = tmp_path_factory.mktemp("deploy") / "funcs.sh"
    path.write_text(functions)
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
    assert f"Replacing the nexus warm of olbase@{OLD}" in out
    # The replaced warm may be killed before it gets as far as ssh, so only the last is certain.
    warms = [call for call in ssh_calls if call.startswith(WARM)]
    assert warms[-1] == WARM + NEW
    pulls = [call for call in ssh_calls if "docker build" in call]
    assert len(pulls) == 2
    assert all(NEW in call and OLD not in call for call in pulls)


def test_deploy_images_reuses_an_early_warm_of_the_same_digest(run):
    rc, out, ssh_calls = run(f"start_nexus_warm {NEW}; deploy_images")
    assert rc == 0, out
    assert [call for call in ssh_calls if call.startswith(WARM)] == [WARM + NEW]
    # The warm and both servers' pulls.
    assert sum(call.startswith("-o BatchMode=yes ") for call in ssh_calls) == 3, ssh_calls


def test_a_failed_warm_shows_its_output_and_can_be_retried(run):
    rc, out, ssh_calls = run(
        f"""
        ssh() {{ echo "$*" >> "$SSH_LOG"; echo "the mirror broke"; return 1; }}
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
    assert_exits_soon(int(pid))
    assert not Path(output_file).exists()


def test_check_server_access_reports_every_unreachable_server(run):
    rc, out, _ = run(
        """
        ssh() { case "$*" in *h1* | *h3*) echo "ssh: connect to host $5 port 22: Connection refused" >&2; return 255;; esac; }
        SERVERS="h1 h2 h3" check_server_access || echo "rc=$?"
        """
    )
    assert rc == 0, out
    assert "Could not access h1.test:\n      ssh: connect to host h1.test port 22: Connection refused" in out
    assert "Could not access h3.test:" in out
    assert "Could not access h2.test" not in out
    assert "rc=1" in out


def test_check_server_access_checks_the_servers_at_once(run):
    started = time.monotonic()
    rc, out, _ = run('ssh() { sleep 1; }; SERVERS="h1 h2 h3 h4" check_server_access')
    assert rc == 0, out
    assert time.monotonic() - started < 3, "the four 1s checks ran one after another"


def test_check_server_access_leaves_the_warm_for_the_exit_trap(run):
    # The wizard checks access while the warm may still be pulling.
    rc, out, _ = run(
        f"""
        ssh() {{ case "$*" in *usermod*) return 0;; esac; exec sleep 30; }}
        start_nexus_warm {NEW} > /dev/null
        echo "pid=$NEXUS_WARM_PID"
        sleep 0.3  # see test_any_exit_stops_the_warm
        check_server_access > /dev/null
        exit 1
        """
    )
    assert rc == 1, out
    pid = int(re.search(r"pid=(\d+)", out)[1])
    assert_exits_soon(pid)


def test_check_server_storage_reports_low_space_and_unreachable_servers(run):
    # ssh runs the remote command here, against a fake df: full has 1KB free on /1.
    rc, out, _ = run(
        r"""
        sudo() { "$@"; }
        df() {
            if [ "$1" = -h ]; then echo "/dev/sdb1  100G  100G  1K  100% /1"; return; fi
            echo "/dev/sda1 100 50 5000000000 50% /"
            case "$HOST" in full.test) echo "/dev/sdb1 100 50 1000 99% /1";; esac
        }
        ssh() {
            [ "$1 $2" = "-o BatchMode=yes" ] && shift 2
            case "$1" in gone.test) echo "ssh: Could not resolve hostname gone.test" >&2; return 255;; esac
            HOST=$1 eval "$2"
        }
        SERVERS="roomy full gone" check_server_storage || echo "rc=$?"
        """
    )
    assert rc == 0, out
    assert "Storage check failed on full.test:\n      Less than 2GB free:\n      /dev/sdb1  100G  100G  1K  100% /1" in out
    assert "Storage check failed on gone.test:\n      ssh: Could not resolve hostname gone.test" in out
    assert "Storage check failed on roomy.test" not in out
    assert "rc=1" in out


@pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")
def test_a_failed_github_lookup_does_not_pass_the_image_check(run):
    rate_limited = '{"message": "API rate limit exceeded for 192.0.2.1."}'
    rc, out, _ = run("unset -f jq; check_olbase_image_up_to_date || echo not-up-to-date", curl_answer=rate_limited)
    assert rc == 0, out
    assert "Couldn't get the latest commit from GitHub" in out
    assert "not-up-to-date" in out
    assert "✓ Docker image is up-to-date" not in out


def test_github_api_uses_gh_when_it_works(run):
    rc, out, _ = run("""gh() { echo '{"from": "gh"}'; }; github_api repos/x/y""", curl_answer='{"from": "curl"}')
    assert rc == 0, out
    assert out.strip() == '{"from": "gh"}'
