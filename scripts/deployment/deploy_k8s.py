#!/usr/bin/env python3
"""Point Kubernetes (us-west-1-p01) at one Open Library commit: deploy.sh's k8s step.

    deploy_k8s.py <deploy dir> [full commit SHA]   # SHA defaults to <deploy dir>/openlibrary's HEAD

Argo CD deploys whatever the ol-web chart's branch of application-manifests pins. Its bump script
pins olbase:<sha12> by digest and copies that commit's FastAPI routes; this commits and pushes that.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn, TextIO

REPO = os.environ.get("K8S_MANIFESTS_REPO", "git@git.archive.org:platform-engineering/application-manifests.git")
BRANCH = os.environ.get("K8S_MANIFESTS_BRANCH", "drini-ol-web")
# Kubernetes only: the production hostname (openlibrary.org) also reaches the VMs, which don't run this build yet.
STATUS_URL = os.environ.get("K8S_STATUS_URL", "https://ol-web.p01.us-west-1.archive.org/status.json")
WINDOW = 30  # the share of new-build answers is judged over this many of the latest requests
CONTINUE_AT = 1 / 3  # continue once this share of the window comes from pods running the new build
POLL_SECONDS = 2
GIVE_UP_SECONDS = 10 * 60
RED, YELLOW, GREEN, BOLD = "31", "33", "32", "1"


def color(code: str, text: str, stream: TextIO = sys.stdout) -> str:
    """ANSI color, only when `stream` is a terminal: piped output (tee, logs) and NO_COLOR stay plain."""
    return f"\033[{code}m{text}\033[0m" if stream.isatty() and "NO_COLOR" not in os.environ else text


def fail(message: str) -> NoReturn:
    sys.exit(color(RED, f"[Error] {message}", sys.stderr))  # sys.exit prints it to stderr


def ask(prompt: str, default: str) -> bool:
    try:
        return (input(color(BOLD, prompt)).strip() or default).lower() in ("y", "yes")
    except EOFError:
        return default == "y"


def run(*cmd, cwd=None, check=True) -> int:
    return subprocess.run(cmd, cwd=cwd, check=check).returncode


def olbase_digest(tag: str) -> str:
    try:
        with urllib.request.urlopen(f"https://hub.docker.com/v2/repositories/openlibrary/olbase/tags/{tag}", timeout=30) as r:
            if digest := json.load(r).get("digest"):
                return digest
            raise ValueError("no digest in the response")
    except (OSError, ValueError) as e:  # network and HTTP errors are OSErrors
        fail(f"Couldn't get the digest of openlibrary/olbase:{tag} from Docker Hub ({e}); has olbase built it?")


def fetch_status(url: str) -> dict | None:
    """The server's /status.json, or None when it can't answer with one.

    Old pods don't have the route and answer 200 with an HTML page, so only a JSON body counts.
    """
    request = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(request, timeout=5) as r:
            body = json.load(r)
    except OSError, ValueError:  # network and HTTP errors are OSErrors; ValueError covers a non-JSON body
        return None
    return body if isinstance(body, dict) else None


class Rollout:
    """What polling /status.json has seen of the pods taking over from the old ones."""

    def __init__(self, sha: str) -> None:
        self.sha = sha
        self.requests = 0
        self.on_new = 0  # requests answered by a pod running `sha`
        self.recent: deque[bool] = deque(maxlen=WINDOW)
        self.new_pods: set[str] = set()  # distinct pods seen running `sha`

    def record(self, status: dict | None) -> None:
        status = status or {}
        is_new = status.get("software_version") == self.sha
        self.requests += 1
        self.on_new += is_new
        self.recent.append(is_new)
        if is_new:
            self.new_pods.add(str(status.get("host")))

    @property
    def share(self) -> float:
        return sum(self.recent) / len(self.recent) if self.recent else 0.0

    @property
    def done(self) -> bool:
        return len(self.recent) == WINDOW and self.share >= CONTINUE_AT

    def line(self) -> str:
        tag = self.sha[:12]
        return (
            f"{time.strftime('%H:%M:%S')}  {self.requests} requests, {self.on_new} from {tag}, {len(self.new_pods)} pods seen on it"
            f"  |  last {len(self.recent)}/{WINDOW}: {self.share:.0%} on {tag}, continuing at {CONTINUE_AT:.0%}"
        )


def wait_for_rollout(sha: str, fetch: Callable[[str], dict | None] = fetch_status, sleep: Callable[[float], None] = time.sleep) -> bool:
    """Poll STATUS_URL until enough of the latest answers come from pods running `sha`. False on timeout or Ctrl-C."""
    rollout = Rollout(sha)
    live = sys.stdout.isatty()
    print(f"[Now] Polling {STATUS_URL} until {CONTINUE_AT:.0%} of the last {WINDOW} answers are from {sha[:12]} (Ctrl-C to check by hand)")
    print("      Argo CD takes a few minutes to pick up the push and start the rollout, so expect 0% until then.")
    deadline = time.monotonic() + GIVE_UP_SECONDS
    try:
        while time.monotonic() < deadline:
            rollout.record(fetch(STATUS_URL))
            if live:
                print("\r\033[K" + rollout.line(), end="", flush=True)
            elif rollout.requests % 10 == 0:
                print(rollout.line(), flush=True)
            if rollout.done:
                break
            sleep(POLL_SECONDS)
    except KeyboardInterrupt:
        pass
    if live:
        print()
    return rollout.done


def main(deploy_dir: Path, sha: str = "") -> None:
    if not sha and (deploy_dir / "openlibrary/.git").is_dir():
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=deploy_dir / "openlibrary", check=True, stdout=subprocess.PIPE, text=True).stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        fail("Pass the full 40-character commit SHA to deploy, or run the openlibrary step first.")
    tag = sha[:12]
    print(f"[Now] Deploying openlibrary {tag} to Kubernetes")

    # The VMs run olbase:latest; Kubernetes should run the same build.
    if (digest := olbase_digest(tag)) != (latest := olbase_digest("latest")):
        print(color(YELLOW, f"[Warning] olbase:{tag} ({digest}) is not olbase:latest ({latest}),"))
        print(color(YELLOW, "          so Kubernetes would run a different build from the VMs."))
        if not ask(f"Deploy olbase:{tag} to Kubernetes anyway? [y/N]...", "n"):
            sys.exit(1)

    manifests = deploy_dir / "application-manifests"
    shutil.rmtree(manifests, ignore_errors=True)
    run("git", "clone", "-q", "--depth=1", "--branch", BRANCH, REPO, str(manifests))
    previous = re.search(r"^  tag: ([0-9a-f]{12})$", (manifests / "ol-web/values.yaml").read_text(), re.MULTILINE)
    run(sys.executable, str(manifests / "ol-web/scripts/bump-openlibrary.py"), sha)
    if run("git", "diff", "--quiet", cwd=manifests, check=False) == 0:
        print(f"[Info] Kubernetes already runs {tag}.")
        return
    run("git", "--no-pager", "diff", "--stat", cwd=manifests)
    if not ask(f"[Now] Push this to {BRANCH}? Argo CD rolls it out. [Y/n]...", "y"):
        sys.exit("[Info] Not pushed; Kubernetes stays on its current version.")
    run("git", "commit", "-q", "-am", f"ol-web: deploy openlibrary {tag}", cwd=manifests)
    run("git", "push", "-q", "origin", f"HEAD:{BRANCH}", cwd=manifests)
    print(color(GREEN, "✓ Pushed.") + f" Argo CD rolls {tag} out in a few minutes. To watch it (done when App Health is Healthy")
    print("  and each Deployment is down to one Replica Set, with every pod ready):")
    print("  https://argocd.p01.us-west-1.archive.org/applications/argocd/openlibrary?view=pods&podSortMode=parentResource")
    print("  Errors and latency: https://grafana.p01.us-west-1.archive.org/d/ra28gwx/k8s")
    if wait_for_rollout(sha):
        print(color(GREEN, f"✓ Pods are answering as {tag}."))
        return
    if not ask(f"[Now] Are all Kubernetes pods on {tag} and healthy? [y/N]...", "n"):
        rollback = f"./scripts/deployment/deploy.sh k8s $(git rev-parse {previous[1]})" if previous else "./scripts/deployment/deploy.sh k8s <previous sha>"
        fail(f"Kubernetes isn't healthy on {tag}. To roll it back: {rollback}")


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]), *sys.argv[2:3])
    except subprocess.CalledProcessError as e:
        fail(f"{' '.join(e.cmd)} failed.")  # the command has already said why
    except KeyboardInterrupt:
        sys.exit(1)
