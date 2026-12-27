"""Serve the built service worker script."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import Response

router = APIRouter()

SW_PATH = Path(__file__).resolve().parents[2] / "static/build/js/sw.js"


@router.get("/sw.js", include_in_schema=False)
def service_worker() -> Response:
    return Response(content=SW_PATH.read_text(encoding="utf-8"), media_type="text/javascript")
