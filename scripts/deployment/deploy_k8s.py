#!/usr/bin/env python3
"""Point Kubernetes (us-west-1-p01) at one Open Library commit: deploy.sh's k8s step.

    deploy_k8s.py <deploy dir> [full commit SHA]           # push, then watch the rollout
    deploy_k8s.py <deploy dir> [full commit SHA] --push    # push only
    deploy_k8s.py <deploy dir> [full commit SHA] --watch   # watch the rollout of an earlier push
    # SHA defaults to <deploy dir>/openlibrary's HEAD

Argo CD deploys whatever the ol-web chart's branch of application-manifests pins. Its bump script
pins olbase:<sha12> by digest and copies that commit's FastAPI routes; this commits and pushes that.
"""

import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from collections import deque
from pathlib import Path
from typing import NoReturn, TextIO

REPO = os.environ.get("K8S_MANIFESTS_REPO", "git@git.archive.org:platform-engineering/application-manifests.git")
BRANCH = os.environ.get("K8S_MANIFESTS_BRANCH", "drini-ol-web")
STATUS_URL = os.environ.get("K8S_STATUS_URL", "https://openlibrary.org/status.json")
WINDOW = 30  # the share of new-build answers is judged over this many of the latest requests
# Continue once this share of the window comes from pods running the new build: enough to show new pods start and serve.
CONTINUE_AT = 0.15
POLL_SECONDS = 2
# Network and HTTP errors are OSErrors; HTTPException covers a response cut off mid-body (a pod shutting down); ValueError
# covers a body that isn't JSON. A tuple, because `ruff format` rewrites `except (A, B):` without parentheses, which only
# Python 3.14 parses and deploy.sh may run an older python3.
NO_ANSWER = (OSError, http.client.HTTPException, ValueError)
GIVE_UP_SECONDS = 10 * 60
RED, YELLOW, GREEN, BOLD = "31", "33", "32", "1"


def color(code: str, text: str, stream: TextIO = sys.stdout) -> str:
    """ANSI color, only when `stream` is a terminal: piped output (tee, logs) and NO_COLOR stay plain."""
    return f"\033[{code}m{text}\033[0m" if stream.isatty() and "NO_COLOR" not in os.environ else text


def fail(message: str) -> NoReturn:
    sys.exit(color(RED, f"[Error] {message}", sys.stderr))  # sys.exit prints it to stderr


def ask(prompt: str, default: str) -> bool:
    """Ask through bash's `read`, like every other prompt in deploy.sh; Python's input() hangs in some Git Bash terminals."""
    answer = subprocess.run(
        ["bash", "-c", 'read -r -p "$1" a; echo "$a"', "ask", color(BOLD, prompt)], stdout=subprocess.PIPE, text=True, check=False
    ).stdout.strip()
    return (answer or default).lower() in ("y", "yes")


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
    except NO_ANSWER:
        return None
    return body if isinstance(body, dict) else None


def wait_for_rollout(sha: str) -> bool:
    """Poll STATUS_URL until enough of the latest answers come from pods running `sha`. False on timeout."""
    live = sys.stdout.isatty()
    recent: deque[bool] = deque(maxlen=WINDOW)  # whether each of the latest answers came from `sha`
    pods: set[str] = set()
    requests = 0
    print(color(BOLD, f"[Now] Waiting until {CONTINUE_AT:.0%} of the last {WINDOW} answers come from {sha[:12]} pods"))
    print(f"      Polling {STATUS_URL}")
    print("      Argo CD takes a few minutes to pick up the push and start the rollout, so expect 0% until then.")
    deadline = time.monotonic() + GIVE_UP_SECONDS
    try:
        while time.monotonic() < deadline:
            status = fetch_status(STATUS_URL) or {}
            requests += 1
            recent.append(status.get("software_version") == sha)
            if recent[-1] and (host := status.get("host")):
                pods.add(host)
            share = sum(recent) / len(recent)
            done = len(recent) == WINDOW and share >= CONTINUE_AT
            percent = color(GREEN if done else YELLOW, f"{share:4.0%}")
            line = f"      {time.strftime('%H:%M:%S')}  {percent} of the last {len(recent):2}/{WINDOW}, new pods seen: {len(pods)}"
            if live:
                print("\r\033[K" + line, end="", flush=True)
            elif done or requests % 10 == 0:
                print(line, flush=True)
            if done:
                return True
            time.sleep(POLL_SECONDS)
    finally:
        if live:
            print()
    print(color(YELLOW, f"[Warning] Fewer than {CONTINUE_AT:.0%} of the answers came from {sha[:12]} pods in {GIVE_UP_SECONDS // 60} minutes."))
    return False


def push(deploy_dir: Path, sha: str) -> None:
    tag = sha[:12]
    print(color(BOLD, f"[Now] Deploying openlibrary {tag} to Kubernetes"))

    # The VMs run olbase:latest; Kubernetes should run the same build.
    if (digest := olbase_digest(tag)) != (latest := olbase_digest("latest")):
        print(color(YELLOW, f"[Warning] olbase:{tag} ({digest}) is not olbase:latest ({latest}),"))
        print(color(YELLOW, "          so Kubernetes would run a different build from the VMs."))
        if not ask(f"Deploy olbase:{tag} to Kubernetes anyway? [y/N]...", "n"):
            sys.exit(1)

    manifests = deploy_dir / "application-manifests"
    shutil.rmtree(manifests, ignore_errors=True)
    run("git", "clone", "-q", "--depth=1", "--branch", BRANCH, REPO, str(manifests))
    run(sys.executable, str(manifests / "ol-web/scripts/bump-openlibrary.py"), sha)
    if run("git", "diff", "--quiet", cwd=manifests, check=False) == 0:
        print(f"[Info] Kubernetes already runs {tag}.")
        return
    run("git", "--no-pager", "diff", "--stat", cwd=manifests)
    if not ask(f"[Now] Push this to {BRANCH}? Argo CD rolls it out. [Y/n]...", "y"):
        sys.exit("[Info] Not pushed; Kubernetes stays on its current version.")
    run("git", "commit", "-q", "-am", f"ol-web: deploy openlibrary {tag}", cwd=manifests)
    run("git", "push", "-q", "origin", f"HEAD:{BRANCH}", cwd=manifests)
    print(color(GREEN, "✓ Pushed.") + f" Argo CD rolls {tag} out in a few minutes.")
    print("  Pods: https://argocd.p01.us-west-1.archive.org/applications/argocd/openlibrary?view=pods&podSortMode=parentResource")
    print("  Errors and latency: https://grafana.p01.us-west-1.archive.org/d/ra28gwx/k8s")


def previous_tag(deploy_dir: Path) -> str | None:
    """The olbase tag ol-web pinned before the push: the parent of the commit push() made in its shallow clone."""
    manifests = deploy_dir / "application-manifests"
    if not manifests.is_dir():
        return None
    values = subprocess.run(["git", "show", "HEAD~1:ol-web/values.yaml"], cwd=manifests, stdout=subprocess.PIPE, text=True, check=False).stdout
    match = re.search(r"^  tag: ([0-9a-f]{12})$", values, re.MULTILINE)
    return match[1] if match else None


def watch(deploy_dir: Path, sha: str) -> None:
    tag = sha[:12]
    if wait_for_rollout(sha):
        print(color(GREEN, f"✓ Pods are answering as {tag}."))
        return
    print("  Check the Pods link: it's done when App Health is Healthy and each Deployment is down to one")
    print("  Replica Set, with every pod ready.")
    if not ask(f"[Now] Are all Kubernetes pods on {tag} and healthy? [y/N]...", "n"):
        previous = previous_tag(deploy_dir)
        rollback = f"./scripts/deployment/deploy.sh k8s $(git rev-parse {previous})" if previous else "./scripts/deployment/deploy.sh k8s <previous sha>"
        fail(f"Kubernetes isn't healthy on {tag}. To roll it back: {rollback}")


def main(deploy_dir: Path, *args: str) -> None:
    modes = {a for a in args if a.startswith("--")}
    if not modes <= {"--push", "--watch"} or len(modes) > 1:
        fail(f"Unknown or conflicting options: {' '.join(sorted(modes))}")
    sha = next((a for a in args if not a.startswith("--")), "")
    if not sha and (deploy_dir / "openlibrary/.git").is_dir():
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=deploy_dir / "openlibrary", check=True, stdout=subprocess.PIPE, text=True).stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        fail("Pass the full 40-character commit SHA to deploy, or run the openlibrary step first.")
    if "--watch" not in modes:
        push(deploy_dir, sha)
    if "--push" not in modes:
        watch(deploy_dir, sha)


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]), *sys.argv[2:])
    except subprocess.CalledProcessError as e:
        fail(f"{' '.join(e.cmd)} failed.")  # the command has already said why
    except KeyboardInterrupt:
        sys.exit(1)
