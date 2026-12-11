"""Push a scheduled job's numbers to VictoriaMetrics and print its `job_summary` line.

Every job reports through two metric families, so one dashboard can show any job:

    ol_job_count_total{cronjob="...",name="...",<labels>}
    ol_job_value{cronjob="...",name="...",<labels>}

Nothing is pushed unless `OL_JOB_METRICS_URL` is set.
"""

from __future__ import annotations

import logging
import re
import signal
import threading
from typing import Any, Self

import requests

from openlibrary.settings import get_settings

logger = logging.getLogger("openlibrary.job_metrics")

LABEL_NAME_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")
RESERVED_LABELS = ("cronjob", "name")
PUSH_TIMEOUT_SECONDS = 5
SIGTERM_EXIT_CODE = 143

Key = tuple[str, tuple[tuple[str, str], ...]]


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _make_key(name: str, labels: dict[str, Any]) -> Key:
    for label in labels:
        if not LABEL_NAME_RE.fullmatch(label):
            raise ValueError(f"Invalid label name: {label!r}")
        if label in RESERVED_LABELS:
            raise ValueError(f"Label name is reserved: {label!r}")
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
        self._thread: threading.Thread | None = None
        self._warned = False
        self._previous_sigterm: Any = None
        self._sigterm_installed = False

    def inc(self, name: str, n: float = 1, /, **labels: Any) -> None:
        key = _make_key(name, labels)
        with self._lock:
            self._counters[key] = self._counters.get(key, 0) + n

    def set(self, name: str, value: float, /, **labels: Any) -> None:
        key = _make_key(name, labels)
        with self._lock:
            self._values[key] = value

    def summary(self, **fields: Any) -> None:
        """Add fields that appear only in the `job_summary` line, not in the pushed metrics."""
        with self._lock:
            self._extra_summary.update(fields)

    def render(self) -> str:
        with self._lock:
            counters = dict(self._counters)
            values = dict(self._values)
        lines = [self._sample("ol_job_count_total", key, v) for key, v in counters.items()]
        lines += [self._sample("ol_job_value", key, v) for key, v in values.items()]
        return "\n".join(lines) + "\n" if lines else ""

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
            requests.post(url, data=body.encode(), timeout=PUSH_TIMEOUT_SECONDS).raise_for_status()
        except requests.RequestException as e:
            if not self._warned:
                self._warned = True
                logger.warning("Pushing job metrics failed: %s", e)

    def _push_loop(self) -> None:
        while not self._stop.wait(self.push_interval):
            self.push()

    def _on_sigterm(self, signum, frame) -> None:
        raise SystemExit(SIGTERM_EXIT_CODE)

    def __enter__(self) -> Self:
        if threading.current_thread() is threading.main_thread():
            self._previous_sigterm = signal.signal(signal.SIGTERM, self._on_sigterm)
            self._sigterm_installed = True
        self._thread = threading.Thread(target=self._push_loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join()
        if self._sigterm_installed:
            signal.signal(signal.SIGTERM, self._previous_sigterm)
        self.push()
        print(self.summary_line(), flush=True)
