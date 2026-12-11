"""Fixed files served at the site root, outside /static/."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import Response

router = APIRouter()

STATIC_DIR = Path(__file__).resolve().parents[2] / "static"


@router.api_route("/opensearch.xml", methods=["GET", "HEAD"], include_in_schema=False)
def opensearch_xml() -> Response:
    # text/plain without a charset, as web.py has always sent it: Response adds "; charset=utf-8" to a media_type.
    return Response((STATIC_DIR / "opensearch.xml").read_bytes(), headers={"Content-Type": "text/plain"})
