"""Push a scheduled job's numbers to VictoriaMetrics and print its `job_summary` line.

Every job reports through two metric families, so one dashboard can show any job:

    ol_job_count_total{cronjob="...",name="...",<labels>}
    ol_job_value{cronjob="...",name="...",<labels>}

Nothing is pushed unless `OL_JOB_METRICS_URL` is set.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Self

import httpx2

from openlibrary.settings import get_settings

logger = logging.getLogger("openlibrary.job_metrics")

SIGTERM_EXIT_CODE = 143

Key = tuple[str, tuple[tuple[str, str], ...]]


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _make_key(name: str, labels: dict[str, Any]) -> Key:
    return name, tuple(sorted((k, str(v)) for k, v in labels.items()))


class JobMetrics:
    def __init__(self, cronjob: str, push_interval: float = 30):
        self.cronjob = cronjob
        self.push_interval = push_interval
        self._counters: dict[Key, float] = {}
        self._values: dict[Key, float] = {}
        self._extra_summary: dict[str, Any] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._push_loop, daemon=True)
        self._warned = False
        self._progress_warned = False
        self._previous_sigterm: Any = None

    def inc(self, name: str, n: float = 1, /, **labels: Any) -> None:
        key = _make_key(name, labels)
        with self._lock:
            self._counters[key] = self._counters.get(key, 0) + n

    def set(self, name: str, value: float, /, **labels: Any) -> None:
        key = _make_key(name, labels)
        with self._lock:
            self._values[key] = value

    @contextmanager
    def timed(self, name: str, /, **labels: Any) -> Iterator[None]:
        """Set `name` to the seconds the block took, unless it raises."""
        started = time.monotonic()
        yield
        self.set(name, round(time.monotonic() - started, 1), **labels)

    def summary(self, **fields: Any) -> None:
        """Add fields that appear only in the `job_summary` line, not in the pushed metrics."""
        with self._lock:
            self._extra_summary.update(fields)

    def progress(self, done: int, total: int) -> None:
        """Report `done/total` as this step's progress in Argo Workflows. Does nothing outside a Workflow."""
        if not (path := os.environ.get("ARGO_PROGRESS_FILE")):
            return
        try:
            with open(path, "w") as f:
                f.write(f"{done}/{total}")
        except OSError as e:
            if not self._progress_warned:
                self._progress_warned = True
                logger.warning("Writing progress failed: %s", e)

    def render(self) -> str:
        with self._lock:
            counters = dict(self._counters)
            values = dict(self._values)
        samples = [self._sample("ol_job_count_total", key, v) for key, v in counters.items()]
        samples += [self._sample("ol_job_value", key, v) for key, v in values.items()]
        return "".join(f"{sample}\n" for sample in samples)

    def _sample(self, family: str, key: Key, value: float) -> str:
        name, labels = key
        pairs = [("cronjob", self.cronjob), ("name", name), *labels]
        label_text = ",".join(f'{k}="{_escape(v)}"' for k, v in pairs)
        return f"{family}{{{label_text}}} {value}"

    def summary_line(self) -> str:
        with self._lock:
            items = [*self._counters.items(), *self._values.items()]
            extra = dict(self._extra_summary)
        fields = {"_".join([name, *(v for _, v in labels)]): value for (name, labels), value in items}
        fields.update(extra)
        return " ".join([f"job_summary job={self.cronjob}", *(f"{k}={v}" for k, v in fields.items())])

    def push(self) -> None:
        try:
            url = get_settings().job_metrics_url
        except RuntimeError:
            return
        if not url or not (body := self.render()):
            return
        try:
            # The URL is inside the cluster; scripts that run setup_requests() export IA's proxy, which refuses it.
            httpx2.post(url, content=body.encode(), timeout=5, trust_env=False).raise_for_status()
        except httpx2.HTTPError as e:
            if not self._warned:
                self._warned = True
                logger.warning("Pushing job metrics failed: %s", e)

    def _push_loop(self) -> None:
        while not self._stop.wait(self.push_interval):
            self.push()

    def __enter__(self) -> Self:
        self._previous_sigterm = signal.signal(signal.SIGTERM, lambda *_: sys.exit(SIGTERM_EXIT_CODE))
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop.set()
        self._thread.join()
        signal.signal(signal.SIGTERM, self._previous_sigterm)
        self.push()
        print(self.summary_line(), flush=True)
