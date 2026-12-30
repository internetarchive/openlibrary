"""Runs the mock for the tests in this directory.

By default it's compiled and started on a free port, so the tests need Go but no
containers. Without Go, as in the `home` container, the mockservices container is used:

    docker compose run --rm home pytest docker/mockservices/tests

Set MOCKSERVICES_URL and MAILPIT_URL to test one running somewhere else.
"""

import contextlib
import email
import os
import pathlib
import re
import shutil
import socketserver
import subprocess
import threading
import time

import pytest
import requests

SOURCE = pathlib.Path(__file__).parents[1]
CONTAINER_URL = os.environ.get("MOCKSERVICES_URL") or (None if shutil.which("go") else "http://mockservices:8090")
MAILPIT_URL = os.environ.get("MAILPIT_URL", "http://mockservices:8025")


class MailServer(socketserver.ThreadingTCPServer):
    """Stands in for mailpit: accepts any email and keeps it."""

    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), MailHandler)
        self.messages = []


class MailHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"220 ready\r\n")
        while line := self.rfile.readline():
            command = line[:4].upper()
            if command == b"DATA":
                self.wfile.write(b"354 go ahead\r\n")
                self.server.messages.append(email.message_from_bytes(b"".join(iter(self.rfile.readline, b".\r\n"))))
            self.wfile.write(b"221 bye\r\n" if command == b"QUIT" else b"250 ok\r\n")
            if command == b"QUIT":
                return


@pytest.fixture(scope="session")
def run_mock(tmp_path_factory):
    """A context manager that runs a separate mock, given its flags and environment, and gives its URL."""
    if not shutil.which("go"):
        pytest.skip("needs Go")
    directory = tmp_path_factory.mktemp("mockservices")
    binary = directory / "mockservices"
    subprocess.run(["go", "build", "-o", binary, "."], cwd=SOURCE, check=True)

    @contextlib.contextmanager
    def run(*flags, **env):
        # Logs to a file: once a pipe nobody reads is full, the mock would stop responding
        log = directory / f"{time.monotonic_ns()}.log"
        command = [binary, "-addr", "127.0.0.1:0", *flags]
        with log.open("w") as stderr, subprocess.Popen(command, stderr=stderr, env=os.environ | env) as process:
            try:
                yield f"http://{_wait_for_address(process, log)}"
            finally:
                process.terminate()

    return run


def _wait_for_address(process, log):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and process.poll() is None:
        if match := re.search(r"listening on (\S+)\n", log.read_text()):
            return match[1]
        time.sleep(0.05)
    pytest.fail(f"the mock didn't start:\n{log.read_text()}")


@pytest.fixture(scope="session")
def mail_server():
    with MailServer() as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.shutdown()


@pytest.fixture(scope="session")
def mock_url(request):
    if CONTAINER_URL:
        try:
            requests.get(f"{CONTAINER_URL}/health", timeout=5).raise_for_status()
        except requests.RequestException:
            if os.environ.get("CI"):
                pytest.fail("CI needs Go to build the mock; skipping would leave it untested")
            pytest.skip("needs Go, or the mockservices container")
        yield CONTAINER_URL
        return

    mail_server = request.getfixturevalue("mail_server")
    with request.getfixturevalue("run_mock")("-smtp", "127.0.0.1:%d" % mail_server.server_address[1]) as url:
        yield url


@pytest.fixture
def inbox(request, mock_url):
    """A function giving the (subject, text) of each email sent to an address, oldest first."""
    if not CONTAINER_URL:
        messages = request.getfixturevalue("mail_server").messages
        return lambda address: [(m["Subject"], m.get_payload(decode=True).decode()) for m in messages if m["To"] == address]

    def from_mailpit(address):
        found = requests.get(f"{MAILPIT_URL}/api/v1/search", params={"query": f"to:{address}"}, timeout=5).json()["messages"]
        texts = [requests.get(f"{MAILPIT_URL}/api/v1/message/{m['ID']}", timeout=5).json()["Text"] for m in found]
        return list(zip((m["Subject"] for m in found), texts))[::-1]

    return from_mailpit
