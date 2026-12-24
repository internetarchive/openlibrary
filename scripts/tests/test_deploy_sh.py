"""Tests for deploy.sh's nexus warm and server access check.

Each test sources deploy.sh's functions (everything above its CLI dispatch) with gh, curl,
jq, uv and ssh replaced by shell functions, so nothing touches the network or a server.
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
WARM = "-o BatchMode=yes -S none alpha.test docker pull openlibrary/olbase@"
SHA = "0123456789ab" + "c" * 28

PRELUDE = rf"""
gh() {{ return 1; }}  # as if not logged in, so github_api uses curl
curl() {{ echo "$CURL_ANSWER"; }}
jq() {{ cat > /dev/null; echo "$JQ_ANSWER"; }}
uv() {{ :; }}
source "$DEPLOY_FUNCS"
ssh() {{ echo "$*" >> "$SSH_LOG"; }}  # after the source, which defines its own ssh
rm -rf "$DEPLOY_DIR"; DEPLOY_DIR=$(mktemp -d)  # the source made one; the EXIT trap deletes this one
DEPLOY_SHA={SHA}  # so resolve_deploy_sha doesn't ask GitHub
SERVER_SUFFIX=.test
SERVERS="alpha beta"
"""
# For tests of resolve_deploy_sha: git ls-remote answers $LS_REMOTE, and each call is logged.
LS_REMOTE_GIT = r"""
DEPLOY_SHA=""
git() { echo "git $*" >> "$SSH_LOG"; [ "$1" = ls-remote ] && [ -n "$LS_REMOTE" ] && printf '%s\trefs/heads/master\n' "$LS_REMOTE"; }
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
            # So a test that should stop the script fails instead of waiting on a prompt forever.
            timeout=60,
            env={
                **{k: v for k, v in os.environ.items() if k != "AUTO"},
                "DEPLOY_FUNCS": str(deploy_funcs),
                "SSH_LOG": str(ssh_log),
                "CURL_ANSWER": curl_answer,
                "JQ_ANSWER": jq_answer,
            },
        )
        return proc.returncode, proc.stdout + proc.stderr, ssh_log.read_text().splitlines()

    return run


@pytest.mark.parametrize("bash", BASHES)
@pytest.mark.parametrize("ending", ["exit 0", "false", "clean_exit"])
def test_each_run_deletes_only_its_own_deploy_dir(bash, ending, deploy_funcs: Path, tmp_path: Path):
    other_run = tmp_path / "openlibrary_deploy.other"
    (other_run / "openlibrary").mkdir(parents=True)
    proc = subprocess.run(
        [bash, "-c", f'gh() {{ return 1; }}; curl() {{ :; }}; jq() {{ :; }}; source "{deploy_funcs}"; echo "$DEPLOY_DIR"; {ending}'],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        env={**os.environ, "TMPDIR": str(tmp_path)},
    )
    own_dir = Path(proc.stdout.splitlines()[0])
    assert own_dir.parent == tmp_path, proc.stdout + proc.stderr
    assert not own_dir.exists()
    assert (other_run / "openlibrary").is_dir()


@pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")
def test_fetch_olbase_digest_picks_the_amd64_image(run):
    # As Docker Hub lists a two-architecture tag; arm64 isn't always last.
    tag = f'{{"digest": "sha256:{"c" * 64}", "images": [{{"architecture": "arm64", "digest": "{OLD}"}}, {{"architecture": "amd64", "digest": "{NEW}"}}]}}'
    rc, out, _ = run('unset -f jq; fetch_olbase_digest; echo "digest=$OLBASE_DIGEST"', curl_answer=tag)
    assert rc == 0, out
    assert f"digest={NEW}" in out


def test_fetch_olbase_digest_asks_for_the_deploy_commits_tag(run):
    rc, out, _ = run('curl() { echo "curl $*" >&2; echo "$CURL_ANSWER"; }; fetch_olbase_digest')
    assert rc == 0, out
    assert f"https://hub.docker.com/v2/repositories/openlibrary/olbase/tags/{SHA[:12]}" in out


@pytest.mark.parametrize("jq_answer", ["", "null", "sha256:short"])
def test_fetch_olbase_digest_rejects_a_bad_answer(jq_answer, run):
    rc, out, _ = run('fetch_olbase_digest || echo "failed digest=$OLBASE_DIGEST."', jq_answer=jq_answer)
    assert rc == 0, out
    assert "failed digest=." in out


@pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")
def test_fetch_olbase_digest_fails_quietly_on_an_unbuilt_tag(run):
    # Docker Hub's answer for a tag it doesn't have.
    rc, out, _ = run("unset -f jq; fetch_olbase_digest || echo failed", curl_answer='{"message": "httperror 404: tag not found", "errinfo": {}}')
    assert rc == 0, out
    assert out.strip() == "failed"


def test_resolve_deploy_sha_takes_masters_head_once(run):
    # The second answer is a merge after the deploy started: the deploy keeps its commit.
    rc, out, calls = run(
        LS_REMOTE_GIT
        + f"""
        LS_REMOTE={SHA} resolve_deploy_sha
        LS_REMOTE={"d" * 40} resolve_deploy_sha
        echo "sha=$DEPLOY_SHA"
        """
    )
    assert rc == 0, out
    assert f"sha={SHA}" in out
    assert calls == ["git ls-remote https://github.com/internetarchive/openlibrary.git refs/heads/master"]


def test_resolve_deploy_sha_reports_a_missing_branch(run):
    rc, out, _ = run(LS_REMOTE_GIT + "GIT_BRANCH=gone resolve_deploy_sha || echo failed")
    assert rc == 0, out
    assert "Couldn't find the head of the gone branch on GitHub" in out
    assert "failed" in out


@pytest.mark.parametrize("sha", ["0123456789ab", SHA.upper(), SHA + "0"])
def test_resolve_deploy_sha_rejects_a_bad_deploy_sha(sha, run):
    rc, out, calls = run(LS_REMOTE_GIT + f"DEPLOY_SHA={sha} resolve_deploy_sha || echo failed")
    assert rc == 0, out
    assert "DEPLOY_SHA must be a full 40-character lowercase commit SHA" in out
    assert "failed" in out
    assert calls == []


def test_check_olbase_image_built_passes_with_a_digest(run):
    rc, out, _ = run('check_olbase_image_built && echo "built digest=$OLBASE_DIGEST"')
    assert rc == 0, out
    assert f"openlibrary/olbase:{SHA[:12]} is built" in out
    assert f"built digest={NEW}" in out


def test_check_olbase_image_built_fails_without_one(run):
    rc, out, _ = run("check_olbase_image_built || echo not-built", jq_answer="")
    assert rc == 0, out
    assert f"openlibrary/olbase:{SHA[:12]} isn't on Docker Hub" in out
    assert "not-built" in out


def test_start_olbase_build_builds_the_deploy_commit(run):
    rc, out, _ = run(
        """
        gh() { echo "gh $*" >&2; [ "$1" = workflow ] && echo "https://github.com/internetarchive/openlibrary/actions/runs/42"; }
        start_olbase_build && echo "run=$OLBASE_RUN_ID"
        """
    )
    assert rc == 0, out
    assert f"gh workflow run olbase.yaml --repo internetarchive/openlibrary --ref master -f sha={SHA}" in out
    assert "run=42" in out


def test_start_olbase_build_waits_on_a_running_build_of_the_deploy_commit(run):
    rc, out, calls = run(
        """
        gh() {
            echo "gh $*" >> "$SSH_LOG"
            [ "$1" = run ] && echo "https://github.com/internetarchive/openlibrary/actions/runs/7"
        }
        start_olbase_build && echo "run=$OLBASE_RUN_ID"
        """
    )
    assert rc == 0, out
    assert len(calls) == 1, calls
    assert f'.displayTitle == "olbase {SHA}"' in calls[0]
    assert "already running" in out
    assert "run=7" in out


# For tests of deploy_k8s: Docker Hub has the image once `gh run view` has run, and gh and
# python3 calls are logged. The run list finds no build already running.
K8S_STUBS = r"""
DEPLOY_SHA=""
built() { [ -f "$SSH_LOG.built" ] && echo "$JQ_ANSWER"; }
jq() { cat > /dev/null; built; }
gh() {
    echo "gh $*" >> "$SSH_LOG"
    [ "$1 $2" = "run view" ] && touch "$SSH_LOG.built" && echo success
    [ "$1" = workflow ] && echo "https://github.com/internetarchive/openlibrary/actions/runs/42"
    return 0
}
python3() { echo "python3 $*" >> "$SSH_LOG"; }
"""


def test_k8s_builds_a_missing_image_before_pushing(run):
    rc, out, calls = run(K8S_STUBS + f"deploy_k8s {SHA} --push")
    assert rc == 0, out
    assert [c.split(" --")[0] for c in calls[:3]] == ["gh run list", "gh workflow run olbase.yaml", "gh run view 42"], calls
    assert calls[3].startswith("python3 "), calls
    assert calls[3].endswith(f"{SHA} --push"), calls


def test_k8s_skips_the_build_when_the_image_is_there(run, tmp_path):
    (tmp_path / "ssh.log.built").touch()
    rc, out, calls = run(K8S_STUBS + f"deploy_k8s {SHA}")
    assert rc == 0, out
    assert len(calls) == 1, calls
    assert calls[0].startswith("python3 "), calls


def test_k8s_watch_does_not_check_the_image(run):
    rc, out, calls = run(K8S_STUBS + f"deploy_k8s {SHA} --watch")
    assert rc == 0, out
    assert "Docker Hub" not in out
    assert len(calls) == 1, calls


# deploy_k8s_command with no SHA: git ls-remote finds master's head, and deploy_k8s is logged.
K8S_COMMAND_STUBS = (
    LS_REMOTE_GIT
    + r"""
LS_REMOTE=dddddddddddddddddddddddddddddddddddddddd
deploy_k8s() { echo "deploy_k8s $*" >> "$SSH_LOG"; }
"""
)


@pytest.mark.parametrize("args", ["", "--push"])
def test_k8s_command_offers_masters_head(args, run):
    rc, out, calls = run(K8S_COMMAND_STUBS + f"echo y | deploy_k8s_command {args}", jq_answer="Add a thing (#1)")
    assert rc == 0, out
    assert "Add a thing (#1)" in out
    assert calls[-1] == f"deploy_k8s {'d' * 40} {args}".rstrip(), calls


def test_k8s_command_stops_unless_confirmed(run):
    rc, out, calls = run(K8S_COMMAND_STUBS + "echo n | deploy_k8s_command")
    assert rc == 0, out
    assert "Not deploying." in out
    assert not [c for c in calls if c.startswith("deploy_k8s")], calls


def test_k8s_command_with_auto_deploys_without_asking(run):
    rc, out, calls = run(K8S_COMMAND_STUBS + "AUTO=1; deploy_k8s_command < /dev/null", jq_answer="Add a thing (#1)")
    assert rc == 0, out
    assert "Add a thing (#1)" in out
    assert calls[-1] == f"deploy_k8s {'d' * 40}", calls


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ("--auto", "AUTO=1 args="),
        ("k8s --auto", "AUTO=1 args=k8s"),
        (f"k8s --auto {SHA} --push", f"AUTO=1 args=k8s {SHA} --push"),
        (f"k8s {SHA}", f"AUTO= args=k8s {SHA}"),
    ],
)
def test_the_auto_flag_sets_auto_and_is_removed_from_the_arguments(args, expected, run):
    rc, out, _ = run(f'set -- {args}; source "$DEPLOY_FUNCS"; echo "AUTO=$AUTO args=$*"')
    assert rc == 0, out
    assert out.splitlines()[-1] == expected


def test_k8s_command_passes_a_sha_through_without_asking(run):
    rc, out, calls = run(K8S_COMMAND_STUBS + f"deploy_k8s_command {SHA} --push < /dev/null")
    assert rc == 0, out
    assert calls == [f"deploy_k8s {SHA} --push"], calls


@pytest.mark.parametrize("deploy_sha", ["", SHA])
def test_k8s_command_watch_with_no_sha_argument(deploy_sha, run):
    rc, out, calls = run(K8S_STUBS + f"DEPLOY_SHA={deploy_sha}; deploy_k8s_command --watch < /dev/null")
    assert rc == 0, out
    # python3 -u deploy_k8s.py <deploy dir> [sha] --watch
    assert [c.split()[4:] for c in calls] == [[deploy_sha, "--watch"] if deploy_sha else ["--watch"]], calls


def test_deploy_images_rewarms_when_the_digest_changed_after_the_early_warm(run):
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


# ssh for the pre-flight checks: h1 is unreachable, h2 is low on space, and a critical
# cron is running on ol-home0.
PREFLIGHT_SSH = r"""
ssh() {
    while [ "${1#-}" != "$1" ]; do shift 2; done
    echo "$1 $2" >> "$SSH_LOG"
    case "$1:$2" in
        h1.test:*) echo "ssh: connect to host h1.test port 22: Connection refused" >&2; return 255;;
        ol-home0.test:*"ps -ef"*) echo "root 42 1 0 01:00 ? python3 promise_batch_imports.py"; return 1;;
        h2.test:*df*) echo "Less than 2GB free:"; return 1;;
    esac
}
"""


def test_preflight_checks_report_each_failure_with_its_fix(run):
    rc, out, _ = run(PREFLIGHT_SSH + 'SERVERS="h1 h2 h3" preflight_checks || echo "rc=$?"')
    assert rc == 0, out
    assert "access failed on h1.test:\n      ssh: connect to host h1.test port 22: Connection refused" in out
    assert "storage failed on h2.test:\n      Less than 2GB free:" in out
    assert "crons failed on ol-home0.test:\n      root 42 1 0 01:00 ? python3 promise_batch_imports.py" in out
    assert "failed on h3.test" not in out
    assert "storage failed on h1.test" not in out, "an unreachable server's error is shown once"
    assert "ssh to that server once by hand" in out
    assert "set KILL_CRON=1" in out
    assert "some servers have less than 2GB of free space" in out
    assert "rc=1" in out


def test_kill_cron_skips_the_cron_check(run):
    rc, out, ssh_calls = run(PREFLIGHT_SSH + 'KILL_CRON=1 SERVERS="h3" preflight_checks')
    assert rc == 0, out
    assert not any("ps -ef" in call for call in ssh_calls), ssh_calls


def test_the_cron_check_does_not_find_itself(run):
    # On ol-home0, ps lists the check's own command line, which names every critical job.
    rc, out, _ = run(
        """
        ssh() {
            while [ "${1#-}" != "$1" ]; do shift 2; done
            case "$2" in *"ps -ef"*)
                ps() { echo "deploy 7 1 0 01:00 ? bash -c $CHECK"; }
                CHECK=$2 eval "$2";;
            esac
        }
        SERVERS="h3" preflight_checks
        """
    )
    assert rc == 0, out
    assert "crons failed" not in out


def test_cover_archival_on_ol_covers1_fails_the_cron_check(run):
    # ps shows the cron's own command line, from docker/cron/openlibrary.ol_covers1.
    _, out, _ = run(
        """
        ssh() {
            while [ "${1#-}" != "$1" ]; do shift 2; done
            case "$1:$2" in ol-covers1.test:*"ps -ef"*)
                ps() {
                    echo "root 9 1 0 01:00 ? su openlibrary -c PYTHONPATH=/openlibrary python /openlibrary/scripts/cron_wrapper.py" \\
                        "cover-archival /openlibrary/openlibrary/coverstore/archive.py"
                }
                eval "$2";;
            esac
        }
        SERVERS="h3" preflight_checks || echo "rc=$?"
        """
    )
    assert "crons failed on ol-covers1.test:" in out
    assert "crons failed on ol-home0.test" not in out
    assert "rc=1" in out


def test_preflight_checks_run_in_parallel(run):
    started = time.monotonic()
    rc, out, _ = run('ssh() { sleep 1; }; SERVERS="h1 h2 h3 h4" preflight_checks')
    assert rc == 0, out
    assert time.monotonic() - started < 4, "the ten 1s checks ran one after another"


def test_at_most_six_ssh_connections_at_once(run, tmp_path):
    # Each fake ssh notes how many are open as it starts.
    rc, out, ssh_calls = run(
        f"""
        ssh() {{
            local me
            me=$(mktemp "{tmp_path}/open.XXXXXX")
            ls "{tmp_path}" | grep -c '^open' >> "$SSH_LOG"
            sleep 0.3
            rm "$me"
        }}
        SERVERS="h1 h2 h3 h4 h5 h6" preflight_checks
        """
    )
    assert rc == 0, out
    assert len(ssh_calls) == 14, ssh_calls
    assert max(int(n) for n in ssh_calls) <= 6, ssh_calls


def test_preflight_checks_leave_the_warm_for_the_exit_trap(run):
    # The wizard runs these while the warm may still be pulling.
    rc, out, _ = run(
        f"""
        ssh() {{ case "$*" in *"docker pull"*) exec sleep 30;; esac; }}
        start_nexus_warm {NEW} > /dev/null
        echo "pid=$NEXUS_WARM_PID"
        sleep 0.3  # see test_any_exit_stops_the_warm
        preflight_checks > /dev/null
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
            while [ "${1#-}" != "$1" ]; do shift 2; done
            case "$1" in gone.test) echo "ssh: Could not resolve hostname gone.test" >&2; return 255;; esac
            HOST=$1 eval "$2"
        }
        SERVERS="roomy full gone" check_server_storage || echo "rc=$?"
        """
    )
    assert rc == 0, out
    assert "storage failed on full.test:\n      Less than 2GB free:\n      /dev/sdb1  100G  100G  1K  100% /1" in out
    assert "storage failed on gone.test:\n      ssh: Could not resolve hostname gone.test" in out
    assert "storage failed on roomy.test" not in out
    assert "rc=1" in out


def test_github_api_uses_gh_when_it_works(run):
    rc, out, _ = run("""gh() { echo '{"from": "gh"}'; }; github_api repos/x/y""", curl_answer='{"from": "curl"}')
    assert rc == 0, out
    assert out.strip() == '{"from": "gh"}'


def test_ssh_reuses_connections_but_server_jobs_open_their_own(run, tmp_path):
    rc, out, ssh_calls = run(
        f"""
        printf '#!/bin/sh\\necho "$*" >> "$SSH_LOG"\\n' > {tmp_path}/ssh
        chmod +x {tmp_path}/ssh
        source "$DEPLOY_FUNCS"  # its ssh, not the test's
        PATH={tmp_path}:$PATH
        ssh alpha.test uptime
        queue_server_job alpha check true
        run_server_jobs > /dev/null
        bash -c 'echo "child scripts get: $(type -t ssh)"'
        """
    )
    assert rc == 0, out
    reused, job = ssh_calls
    assert "-o ControlMaster=auto" in reused
    assert f"ControlPath={Path.home()}/.ssh/ol-deploy-%C" in reused
    assert job.index("-S none") > job.index("ControlPath="), "-S none must come after the reuse options to override them"
    assert "child scripts get: function" in out
    # %C expands to 40 hex characters; ssh refuses socket paths of 104 bytes or more.
    assert len(f"{Path.home()}/.ssh/ol-deploy-") + 40 < 104


def test_copy_to_servers_streams_the_tarball_in(run, tmp_path):
    (tmp_path / "pkg_new").mkdir()
    (tmp_path / "pkg_new" / "conf.txt").write_text("new")
    subprocess.run(["tar", "-czf", str(tmp_path / "pkg.tar.gz"), "-C", str(tmp_path), "pkg_new"], check=True)
    (tmp_path / "opt" / "pkg_new").mkdir(parents=True)
    (tmp_path / "opt" / "pkg_new" / "stale.txt").write_text("old")
    rc, out, _ = run(
        f"""
        sudo() {{ "$@"; }}
        ssh() {{ while [ "${{1#-}}" != "$1" ]; do shift 2; done; eval "$2"; }}
        SERVERS="alpha" copy_to_servers {tmp_path}/pkg.tar.gz {tmp_path}/opt/pkg_new
        """
    )
    assert rc == 0, out
    assert (tmp_path / "opt" / "pkg_new" / "conf.txt").read_text() == "new"
    assert not (tmp_path / "opt" / "pkg_new" / "stale.txt").exists()


@pytest.mark.parametrize(("answer", "expected_rc"), [("y", 0), ("n", 1)])
def test_local_changes_are_shown_and_asked_about(answer, expected_rc, run):
    rc, out, _ = run(
        f"""
        ssh() {{
            while [ "${{1#-}}" != "$1" ]; do shift 2; done
            case "$1" in beta.test) printf ' M nginx.conf\\n\\ndiff --git a/nginx.conf\\n'; return 1;; esac
        }}
        check_for_local_changes /opt/olsystem <<< {answer}
        echo "went on"
        """
    )
    assert rc == expected_rc, out
    assert "changes failed on beta.test:\n       M nginx.conf" in out
    assert "changes failed on alpha.test" not in out
    assert ("went on" in out) == (answer == "y")


def test_nginx_check_tells_a_missing_certificate_from_a_bad_rule(run):
    # Runs each host's real check command, against a fake docker.
    rc, out, _ = run(
        r"""
        cd() { :; }
        docker() {
            case "$HOST" in
                ol-covers1.test) echo 'nginx: [emerg] cannot load certificate "/etc/letsencrypt/live/x/fullchain.pem": BIO_new_file() failed'; return 1;;
                ol-www1.test) echo 'nginx: [emerg] unknown directive "modsecurity_rulez"'; return 1;;
            esac
            echo "nginx: configuration file /etc/nginx/nginx.conf test is successful"
        }
        ssh() { while [ "${1#-}" != "$1" ]; do shift 2; done; HOST=$1 eval "$2"; }
        SERVERS="ol-home0 ol-www1 ol-covers1 ol-web0" check_nginx_config olsystem
        """
    )
    assert rc == 1, out
    assert 'nginx failed on ol-www1.test:\n      nginx: [emerg] unknown directive "modsecurity_rulez"' in out
    assert "nginx failed on ol-covers1.test:" in out
    # ol-home0 runs no nginx, so it isn't checked.
    assert "ol-home0" not in out
    assert "nginx config test FAILED on one or more hosts" in out
    assert "nginx could not load a TLS certificate" in out


def test_time_is_always_the_bash_keyword():
    # bash 3.2 (macOS's /bin/bash) runs /usr/bin/time for a `time` after if, while, until, !,
    # && or ||, and /usr/bin/time can't run deploy.sh's functions. `{ time f; }` works in every bash.
    misplaced = re.compile(r"(\b(if|while|until)|!|&&|\|\|)\s+time\s")
    lines = DEPLOY_SH.read_text().splitlines()
    assert [f"{n}: {line.strip()}" for n, line in enumerate(lines, 1) if misplaced.search(line)] == []


# For the wizard's first step: deploy.sh is a file in tmp, `git pull` rewrites it when
# $PULL_CHANGES is set, exec reports instead of replacing the shell, and the step after
# the pull ends the run.
WIZARD_PULL = r"""
SCRIPT_DIR="$WIZARD_DIR"
echo "old deploy.sh" > "$SCRIPT_DIR/deploy.sh"
git() {
    echo "git $*" >> "$SSH_LOG"
    if [ "$1" = pull ] && [ -n "${PULL_CHANGES:-}" ]; then echo "new deploy.sh" > "$SCRIPT_DIR/deploy.sh"; fi
}
exec() {
    echo "exec $* RESTARTED=${DEPLOY_WIZARD_RESTARTED:-}"
    if [ -d "$JOB_OUTPUT_DIR" ]; then echo "job dir left"; else echo "job dir cleaned"; fi
    exit 0
}
resolve_deploy_sha() { echo "went on"; exit 0; }
"""


def test_the_wizard_restarts_itself_when_the_pull_changes_deploy_sh(run, tmp_path):
    rc, out, calls = run(f"WIZARD_DIR={tmp_path}; PULL_CHANGES=1" + WIZARD_PULL + "deploy_wizard <<< y")
    assert rc == 0, out
    assert calls == ["git checkout master", "git pull https://github.com/internetarchive/openlibrary.git master"]
    assert "The pull changed deploy.sh; starting it again" in out
    assert re.search(rf"exec \S*bash {re.escape(str(tmp_path))}/deploy.sh RESTARTED=1", out), out
    assert "job dir cleaned" in out
    assert "went on" not in out


def test_the_wizard_goes_on_when_the_pull_leaves_deploy_sh_alone(run, tmp_path):
    rc, out, calls = run(f"WIZARD_DIR={tmp_path}" + WIZARD_PULL + "deploy_wizard <<< y")
    assert rc == 0, out
    assert len(calls) == 2, calls
    assert "exec" not in out
    assert "went on" in out


@pytest.mark.parametrize("setup", ["DEPLOY_WIZARD_RESTARTED=1", "ANSWER=n"], ids=["restarted", "declined"])
def test_the_wizard_skips_the_pull(setup, run, tmp_path):
    rc, out, calls = run(f"WIZARD_DIR={tmp_path}; PULL_CHANGES=1; ANSWER=y; {setup}" + WIZARD_PULL + 'deploy_wizard <<< "$ANSWER"')
    assert rc == 0, out
    assert calls == []
    assert "went on" in out


def test_the_auto_flag_sets_auto_for_the_restart_and_deploy_k8s(run):
    rc, out, _ = run('set -- --auto; source "$DEPLOY_FUNCS"; bash -c \'echo "child AUTO=$AUTO"\'')
    assert rc == 0, out
    assert "child AUTO=1" in out


# For the unattended wizard: every step is a stub that logs its name, and stdin answers
# "n" to anything the wizard still reads, so an ask that isn't skipped shows up.
WIZARD_STEPS = r"""
SCRIPT_DIR=$(mktemp -d)
echo "deploy.sh" > "$SCRIPT_DIR/deploy.sh"
step() { echo "$*" >> "$SSH_LOG"; }
git() { step "git $1"; }
check_olbase_image_built() { return 0; }
start_nexus_warm_early() { :; }
preflight_checks() { return 0; }
deploy_olsystem() { step olsystem; }
wait_for_olbase_image() { :; }
deploy_openlibrary() { step openlibrary; }
deploy_k8s() { step "k8s $2"; }
tag_deploy() { step tag; }
recreate_services() { step restart; }
tag_release() { step release; }
"""


def test_auto_runs_every_default_step_without_announcing(run):
    rc, out, calls = run("AUTO=1" + WIZARD_STEPS + "yes n | deploy_wizard")
    assert rc == 0, out
    assert calls == [
        "git checkout",
        "git pull",
        "k8s --push",
        "tag",
        "olsystem",
        "openlibrary",
        "restart",
        "k8s --watch",
    ]
    assert "Not announcing (auto): Announce deploy to" in out
    assert "Press c" not in out
    assert "[Now] Create and announce release? [N/y]... N (auto)" in out


def test_auto_stops_on_a_failed_preflight_check(run):
    rc, out, calls = run("AUTO=1" + WIZARD_STEPS + "preflight_checks() { return 1; }; yes | deploy_wizard")
    assert rc == 1, out
    assert "Stopping the unattended deploy" in out
    assert "olsystem" not in calls


def test_wizard_tags_the_deploy_even_if_a_vm_step_stops_it(run):
    rc, out, calls = run("AUTO=1" + WIZARD_STEPS + "deploy_openlibrary() { step openlibrary; clean_exit; }; yes n | deploy_wizard")
    assert rc == 1, out
    assert calls[calls.index("k8s --push") + 1] == "tag"


def test_auto_fails_when_tagging_does(run):
    rc, out, calls = run("AUTO=1" + WIZARD_STEPS + "tag_deploy() { step tag; return 1; }; yes n | deploy_wizard")
    assert rc == 1, out
    assert "couldn't tag" in out
    assert calls[-1] == "k8s --watch"


def test_tag_deploy_pushes_the_deploy_commit_without_a_clone(run):
    rc, out, calls = run(
        r"""
        DEPLOY_TAG=deploy-test
        git() { echo "git $*" >> "$SSH_LOG"; [ "$1" != ls-remote ]; }  # ls-remote: the tag doesn't exist yet
        tag_deploy
        """
    )
    assert rc == 0, out
    pushes = [c.split(" push ")[1] for c in calls if " push " in c]
    assert pushes == [
        f"-q git@github.com:internetarchive/openlibrary.git {SHA}:refs/tags/deploy-test",
        f"-q -f git@github.com:internetarchive/openlibrary.git {SHA}:refs/tags/production",
    ]
    assert any(f"fetch -q --depth=1 https://github.com/internetarchive/openlibrary.git {SHA}" in c for c in calls)


@pytest.mark.parametrize("software_version", ["", "unknown", "0123456789ab"])
def test_tag_command_refuses_a_missing_running_commit(software_version, run):
    rc, out, calls = run('DEPLOY_SHA=""; tag_deploy() { step tag; }; step() { echo "$*" >> "$SSH_LOG"; }; yes | tag_command', jq_answer=software_version)
    assert rc == 1, out
    assert "didn't give a commit SHA" in out
    assert "tag" not in calls


def test_tag_command_tags_the_running_commit_once_confirmed(run):
    rc, out, calls = run('DEPLOY_SHA=""; tag_deploy() { echo "tag $DEPLOY_SHA" >> "$SSH_LOG"; }; yes | tag_command', jq_answer=SHA)
    assert rc == 0, out
    assert calls == [f"tag {SHA}"]


def test_tag_deploy_keeps_an_existing_deploy_tag(run):
    rc, out, calls = run('DEPLOY_TAG=deploy-test; git() { echo "git $*" >> "$SSH_LOG"; }; tag_deploy')
    assert rc == 0, out
    assert "already exists" in out
    pushes = [c for c in calls if " push " in c]
    assert len(pushes) == 1
    assert "refs/tags/production" in pushes[0]


def test_wizard_deploys_olsystem_while_olbase_builds(run):
    rc, out, calls = run("AUTO=1" + WIZARD_STEPS + "check_olbase_image_built() { return 1; }; request_olbase_build() { step build; }; yes n | deploy_wizard")
    assert rc == 0, out
    assert calls == [
        "git checkout",
        "git pull",
        "build",
        "olsystem",
        "k8s --push",
        "tag",
        "openlibrary",
        "restart",
        "k8s --watch",
    ]


def test_auto_does_not_overwrite_changes_on_the_servers(run):
    rc, out, _ = run(
        r"""
        AUTO=1
        ssh() { while [ "${1#-}" != "$1" ]; do shift 2; done; [ "$1" = beta.test ] && { echo " M nginx.conf"; return 1; }; return 0; }
        yes | check_for_local_changes /opt/olsystem
        echo "went on"
        """
    )
    assert rc == 1, out
    assert "Continue anyway? n (auto)" in out
    assert "Stopping the unattended deploy" in out
    assert "went on" not in out


def test_auto_gives_up_on_image_pulls_after_three_tries(run):
    rc, out, calls = run(
        """
        AUTO=1
        deploy_images() { echo pull >> "$SSH_LOG"; return 1; }
        # Just deploy_openlibrary's image pull loop, as a function so its `local` works.
        eval "pull_loop() { $(declare -f deploy_openlibrary | sed -n '/local pull_attempts/,/^    done/p') }"
        pull_loop
        """
    )
    assert rc == 1, out
    assert calls == ["pull"] * 3
    assert "Aborting deployment." in out


@pytest.mark.parametrize("failing", ["--push", "--watch"])
def test_auto_fails_when_kubernetes_does(failing, run):
    rc, out, calls = run("AUTO=1" + WIZARD_STEPS + f'deploy_k8s() {{ step "k8s $2"; [ "$2" != {failing} ]; }}; yes n | deploy_wizard')
    assert rc == 1, out
    assert "didn't finish on Kubernetes" in out
    assert "restart" in calls
    assert ("k8s --watch" in calls) == (failing == "--watch")


# For tests of wait_for_olbase_image: Docker Hub has the image after $BUILT_AFTER sleeps.
OLBASE_WAIT = r"""
OLBASE_RUN_ID=42
sleep() { echo "sleep $1" >> "$SSH_LOG"; }
jq() { cat > /dev/null; [ "$(grep -c sleep "$SSH_LOG")" -ge "$BUILT_AFTER" ] && echo "$JQ_ANSWER"; }
"""


def test_wait_for_olbase_image_goes_on_once_the_image_is_there(run):
    rc, out, calls = run("AUTO=1; BUILT_AFTER=2" + OLBASE_WAIT + 'gh() { return 0; }; wait_for_olbase_image; echo "went on"')
    assert rc == 0, out
    assert calls == ["sleep 5", "sleep 5"]
    assert "went on" in out


def test_auto_waits_a_little_for_docker_hub_after_the_build(run):
    rc, out, calls = run("AUTO=1; BUILT_AFTER=2" + OLBASE_WAIT + 'gh() { echo success; }; wait_for_olbase_image; echo "went on"')
    assert rc == 0, out
    assert calls == ["sleep 30", "sleep 30"]
    assert "went on" in out


@pytest.mark.parametrize(("gh", "sleeps"), [("echo failure", 0), ("echo cancelled", 0), ("return 1", 2)])
def test_auto_stops_when_the_olbase_build_cannot_succeed(gh, sleeps, run):
    rc, out, calls = run("AUTO=1; BUILT_AFTER=99" + OLBASE_WAIT + f'gh() {{ {gh}; }}; wait_for_olbase_image; echo "went on"')
    assert rc == 1, out
    assert calls == ["sleep 5"] * sleeps
    assert "Stopping the unattended deploy" in out


@pytest.mark.parametrize(
    ("mounted", "previous"),
    [
        ("olsystem", "live"),  # containers restarted after the last deploy
        ("olsystem_previous", "previous"),  # the last deploy stopped before the restart
        ("olsystem_previous/etc/haproxy.cfg", "previous"),
        ("olsystem_previous//deleted", "live"),
        ("other", "live"),
    ],
)
def test_swap_keeps_the_folder_containers_use(run, tmp_path, mounted, previous):
    for name in ("olsystem", "olsystem_previous", "olsystem_new"):
        (tmp_path / "opt" / name).mkdir(parents=True)
        (tmp_path / "opt" / name / "version").write_text(name.removeprefix("olsystem_").replace("olsystem", "live"))
    (tmp_path / "proc/1").mkdir(parents=True)
    (tmp_path / "proc/1/mountinfo").write_text(f"9 8 254:1 {tmp_path}/opt/{mounted} /olsystem rw - ext4 /dev/vda1 rw\n")
    status, output, _ = run(f"""
sudo() {{ [ "$1" = chown ] || "$@"; }}
eval "$(swap_commands olsystem | sed 's#/opt/#{tmp_path}/opt/#g; s#/proc/#{tmp_path}/proc/#g')"
""")
    assert status == 0, output
    assert (tmp_path / "opt/olsystem/version").read_text() == "new"
    assert (tmp_path / "opt/olsystem_previous/version").read_text() == previous
