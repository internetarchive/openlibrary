"""Tests for GET /sw.js."""

from __future__ import annotations

from typing import TYPE_CHECKING

from openlibrary.fastapi import service_worker

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi.testclient import TestClient


def test_service_worker_returns_the_built_script(fastapi_client: TestClient, tmp_path: Path, monkeypatch):
    script = tmp_path / "sw.js"
    script.write_text("console.log('service worker');", encoding="utf-8")
    monkeypatch.setattr(service_worker, "SW_PATH", script)

    response = fastapi_client.get("/sw.js")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/javascript")
    assert response.text == "console.log('service worker');"
