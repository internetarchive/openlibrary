#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14"
# ///
"""Restart the Docker services on every server at once: deploy.sh's restart step.

SERVERS="ol-home0 ol-covers1" ./scripts/deployment/restart_servers.py  # SERVERS defaults to all of them
"""

import asyncio
import os
import shlex
import shutil
import sys
import time

# Services whose image is pinned, by server, and the command that checks their config. `up` leaves them running with the
# files they mounted when they started, which a deploy has since moved aside, so they are recreated on every restart.
CONFIG_CHECKS = {
    "ol-www1": {"web_haproxy": "haproxy -c -f /usr/local/etc/haproxy/haproxy.cfg", "web_nginx": "nginx -t"},
    "ol-covers1": {"covers_nginx": "nginx -t"},
}
# Through bash, to use the ssh function that deploy.sh exports, which reuses connections. Not on Windows, where `bash` can
# be WSL's, which expands the $ in its arguments. deploy.sh doesn't define that function there anyway.
SSH = ("ssh",) if sys.platform == "win32" else ("bash", "-c", 'ssh "$@"', "ssh")
RED, GREEN, DIM = "31", "32", "2"


def color(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if sys.stdout.isatty() else text


class Step:
    """Docker compose commands to run on a server, stopping at the first that fails."""

    def __init__(self, server: str, name: str, *commands: str):
        self.server, self.name, self.commands = server, name, commands
        self.output: list[str] = []
        self.started = self.seconds = 0.0
        self.ok: bool | None = None

    async def run(self) -> bool:
        self.started = time.monotonic()
        profile = self.server.split(".", maxsplit=1)[0]
        compose_commands = "\n".join(f"docker compose --profile {profile} {command}" for command in self.commands)
        script = f"""
            set -e
            cd /opt/openlibrary
            export HOSTNAME={self.server}
            export COMPOSE_FILE=compose.yaml:compose.production.yaml OLIMAGE={shlex.quote(os.environ.get("OLIMAGE", ""))}
            {compose_commands}
        """
        ssh = await asyncio.create_subprocess_exec(
            *SSH,
            self.server,
            script,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        assert ssh.stdout
        async for line in ssh.stdout:
            self.output.append(line.decode(errors="replace").rstrip())
        self.ok = await ssh.wait() == 0
        self.seconds = time.monotonic() - self.started
        return self.ok

    def __str__(self) -> str:
        if self.ok is not None:
            return f"{color(GREEN, '✓') if self.ok else color(RED, '✗')} {self.name} {self.seconds:.0f}s"
        if self.started:
            now = time.monotonic()
            return f"{'⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'[int(now * 10) % 10]} {self.name} {now - self.started:.0f}s"
        return color(DIM, f"· {self.name}")


def table(servers: list[list[Step]], live: bool = False) -> str:
    """A line per server with its steps. If `live`, also one under it with the latest output of the step that's running."""
    lines = []
    for steps in servers:
        lines.append(f"   {steps[0].server.split('.')[0]:<12}" + "   ".join(map(str, steps)))
        if live:
            output = "".join(step.output[-1].strip() for step in steps if step.output and step.ok is None)
            lines.append(color(DIM, f"{'':15}{output}"[: shutil.get_terminal_size().columns - 1]))
    return "\n".join(lines) + "\n"


async def restart(steps: list[Step]) -> None:
    containers, *pinned_services = steps
    if await containers.run():
        for service in pinned_services:
            await service.run()


async def main() -> None:
    servers = []
    for name in (os.environ.get("SERVERS") or "ol-home0 ol-covers1 ol-www1").split():
        server = name if "." in name else name + (os.environ.get("SERVER_SUFFIX") or ".us.archive.org")
        servers.append(
            [
                Step(server, "containers", "up --no-deps -d"),
                *(
                    Step(server, service, f"run --rm --no-deps -T {service} {check}", f"up -d --no-deps --force-recreate {service}")
                    for service, check in CONFIG_CHECKS.get(name.split(".")[0], {}).items()
                ),
            ]
        )

    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(restart(steps)) for steps in servers]
        redraw = ""
        while sys.stdout.isatty() and not all(task.done() for task in tasks):
            print(redraw + table(servers, live=True), end="", flush=True)
            redraw = f"\033[{2 * len(servers)}A\033[J"  # up to the table's first line, and clear from there
            await asyncio.sleep(0.1)
    print(redraw + table(servers), end="", flush=True)

    unfinished = [step for steps in servers for step in steps if not step.ok]
    for step in unfinished:
        if step.output:
            print(color(RED, f"\n{step.name} failed on {step.server}:"), *step.output, sep="\n      ")
    if unfinished:
        sys.exit(f"\nThese may still run the previous deploy: {', '.join(f'{step.name} on {step.server}' for step in unfinished)}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(1)
