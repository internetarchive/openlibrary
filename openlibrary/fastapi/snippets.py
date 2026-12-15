"""FastAPI endpoints for the /snippets feature.

``pages`` serves the /snippets feed page (``templates/snippets.html.jinja``; the
grid is filled by ``js/snippets.js``). Public read/create are routed to the
iannotate service at the deployment edge, so ``router`` adds only the one
privileged action: a super-librarian deleting a shared snippet (e.g. spam).
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from openlibrary.core import async_cache
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.core.snippets import delete_snippet

# Must stay a runtime import: FastAPI resolves the Depends from this annotation,
# so moving it into a TYPE_CHECKING block would silently disable the auth gate.
from openlibrary.fastapi.auth import SuperLibrarianOrHigherDep  # noqa: TC001
from openlibrary.fastapi.cdn import SNIPPET_IMAGE_URLS_CACHE_KEY
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream.utils import get_coverstore_public_url

router = APIRouter(tags=["snippets"], include_in_schema=False)
pages = APIRouter(route_class=SitePageRoute)


@pages.get("/snippets")
async def snippets_page(user: CurrentUserDep) -> SitePage:
    # TODO: Retire the web.py `snippets` handler once production routes GET /snippets here.
    body = render_jinja_template(
        "snippets.html.jinja",
        can_delete=bool(user and user.is_super_librarian),
        covers_host=get_coverstore_public_url(),
    )
    return SitePage(body, page=PageMeta(title=_("Snippets"), cssfile="snippets"))


@router.delete("/snippets/{snippet_id}")
async def delete_snippet_route(snippet_id: int, _: SuperLibrarianOrHigherDep) -> dict:
    """Delete one shared snippet by its id.

    Restricted to admins/super-librarians (``SuperLibrarianOrHigherDep``). The deletion
    is made server-to-server against the iannotate service. Returns 404 when the
    snippet was already gone or the service could not be reached.
    """
    if not await delete_snippet(snippet_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Snippet not found or could not be deleted",
        )
    # Otherwise /cdn/snippets/ keeps serving the deleted snippet's image until the TTL lapses.
    await async_cache.cache.delete(SNIPPET_IMAGE_URLS_CACHE_KEY)
    return {"deleted": True, "id": snippet_id}
