"""Fixed files served at the site root, outside /static/."""

from fastapi import APIRouter
from fastapi.responses import Response

from openlibrary.asgi_app import STATIC_ROOT

router = APIRouter()


# Only the exact path. Starlette redirects /opensearch.xml/ here with a 307. The format suffixes infogami
# stripped (/opensearch.xml.json, .yml and so on) served this same file, but nothing links to them, so they 404.
@router.api_route("/opensearch.xml", methods=["GET", "HEAD"], include_in_schema=False)
def opensearch_xml() -> Response:
    # text/plain without a charset, as web.py has always sent it: Response adds "; charset=utf-8" to a media_type.
    return Response((STATIC_ROOT / "opensearch.xml").read_bytes(), headers={"Content-Type": "text/plain"})
