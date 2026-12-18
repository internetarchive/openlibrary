"""Fixed files served at the site root, outside /static/."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import Response

router = APIRouter()

STATIC_ROOT = Path(__file__).resolve().parents[2] / "static"


# Only the exact path. Starlette redirects /opensearch.xml/ here with a 307. The format suffixes infogami
# stripped (/opensearch.xml.json, .yml and so on) served this same file, but nothing links to them, so they 404.
@router.api_route("/opensearch.xml", methods=["GET", "HEAD"], include_in_schema=False)
def opensearch_xml() -> Response:
    # text/plain without a charset, as web.py has always sent it: Response adds "; charset=utf-8" to a media_type.
    return Response((STATIC_ROOT / "opensearch.xml").read_bytes(), headers={"Content-Type": "text/plain"})
