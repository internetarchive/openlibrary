"""Disk-cached HTTP with patient retries, shared by the Archive and Wikisource loaders."""

import hashlib
import json
import os
import random
import ssl
import threading
import time
from pathlib import Path

import httpx

CACHE = Path(os.environ.get("BOOKOCR_CACHE", Path(__file__).resolve().parent.parent / ".cache"))
USER_AGENT = "BookOCRBench/0.1 (research prototype)"

_client = httpx.Client(
    headers={"User-Agent": USER_AGENT},
    timeout=httpx.Timeout(120.0, connect=30.0),
    follow_redirects=True,
    verify=ssl.create_default_context(),
)
# Wikimedia throttles per address; one request at a time per host keeps us under it.
_host_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _host_lock(url: str) -> threading.Lock:
    host = httpx.URL(url).host
    with _locks_guard:
        return _host_locks.setdefault(host, threading.Lock())


def cache_path(key: str, suffix: str = "") -> Path:
    digest = hashlib.sha1(key.encode()).hexdigest()
    return CACHE / "http" / digest[:2] / f"{digest}{suffix}"


def get(url: str, *, params: dict | None = None, data: dict | None = None, suffix: str = "", serial: bool = False, max_tries: int = 40) -> Path:
    """Fetch `url` (POST when `data` is given) and return the cached file's path.

    :param serial: hold a per-host lock, for hosts that rate-limit by address.
    """
    key = json.dumps([url, params, data], sort_keys=True)
    path = cache_path(key, suffix)
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = _host_lock(url) if serial else threading.Lock()
    with lock:
        for attempt in range(max_tries):
            try:
                response = _client.post(url, params=params, data=data) if data is not None else _client.get(url, params=params)
            except httpx.HTTPError:
                time.sleep(min(60, 2**attempt) + random.random())
                continue
            if response.status_code == 200:
                tmp = path.with_suffix(f"{path.suffix}.{os.getpid()}.part")
                tmp.write_bytes(response.content)
                tmp.rename(path)
                return path
            if response.status_code in (429, 500, 502, 503, 504):
                retry_after = response.headers.get("retry-after", "")
                delay = float(retry_after) if retry_after.isdigit() else min(60, 2**attempt)
                time.sleep(delay + 1 + random.random() * 2)
                continue
            response.raise_for_status()
    raise RuntimeError(f"gave up on {url} after {max_tries} tries")
