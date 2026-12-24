#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14"
# ///
"""Restart the Docker services on each server: deploy.sh's restart step.

SERVERS="ol-home0 ol-covers1" ./scripts/deployment/restart_servers.py  # SERVERS defaults to all of them
"""

import os
import shlex
import subprocess
import sys

# Services whose image is pinned, by server, and the command that checks their config. `up` leaves them running with the
# files they mounted when they started, which a deploy has since moved aside, so they are recreated on every restart.
CONFIG_CHECKS = {
    "ol-www1": {"web_haproxy": "haproxy -c -f /usr/local/etc/haproxy/haproxy.cfg", "web_nginx": "nginx -t"},
    "ol-covers1": {"covers_nginx": "nginx -t"},
}


def compose(server: str, *commands: str) -> bool:
    """Run docker compose commands on `server`, stopping at the first that fails. Whether they all succeeded."""
    profile = server.split(".", maxsplit=1)[0]
    compose_commands = "\n".join(f"docker compose --profile {profile} {command}" for command in commands)
    script = f"""
        set -e
        cd /opt/openlibrary
        export HOSTNAME=$(host {server} | cut -d ' ' -f 1)
        export COMPOSE_FILE=compose.yaml:compose.production.yaml OLIMAGE={shlex.quote(os.environ.get("OLIMAGE", ""))}
        {compose_commands}
    """
    # Through bash, to use the ssh function that deploy.sh exports, which reuses connections
    return subprocess.run(["bash", "-c", 'ssh "$@"', "ssh", server, script], check=False).returncode == 0


def main() -> None:
    suffix = os.environ.get("SERVER_SUFFIX", "")
    failed = []
    for name in (os.environ.get("SERVERS") or "ol-home0 ol-www1 ol-covers1").split():
        server = name + suffix
        print(f"{server} ...", flush=True)
        if not compose(server, "up --no-deps -d"):
            sys.exit(f"Restarting {server} failed (see above). Any servers after it weren't restarted.")
        for service, check in CONFIG_CHECKS.get(name.split(".")[0], {}).items():
            if not compose(server, f"run --rm --no-deps -T {service} {check}", f"up -d --no-deps --force-recreate {service}"):
                failed.append(f"{service} on {server}")
    if failed:
        sys.exit(f"The config check or recreate failed (see above), so these may still run the previous deploy's config: {', '.join(failed)}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(1)
