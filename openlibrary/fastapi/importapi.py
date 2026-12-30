"""
FastAPI endpoints for import preview.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Form, Query

from openlibrary.fastapi.auth import LibrarianDep  # noqa: TC001
from openlibrary.fastapi.shared.dependencies import ClientIpDep  # noqa: TC001
from openlibrary.plugins.importapi.import_ui import ImportPreviewRequest
from openlibrary.utils.request_context import request_lang, web_ctx_ip

router = APIRouter(tags=["import"])


@request_lang("en")
def _build_preview_response(
    source: str | None,
    provider: str | None,
    identifier: str | None,
    save: bool,
    client_ip: str,
) -> dict:
    try:
        req = ImportPreviewRequest.from_input(
            {
                "source": source,
                "provider": provider,
                "identifier": identifier,
                "save": "true" if save else "false",
            }
        )
    except ValueError as e:
        return {"success": False, "error": str(e)}

    # Importing a cover sends web.ctx.ip to coverstore.
    with web_ctx_ip(client_ip):
        try:
            return dict(req.metadata_provider.do_import(req.identifier, req.save))
        except ValueError as e:
            return {"success": False, "error": str(e)}


@router.get("/import/preview.json")
def import_preview_json_get(
    _: LibrarianDep,
    client_ip: ClientIpDep,
    source: Annotated[
        str | None,
        Query(
            description="Source in format 'provider:identifier' (e.g. 'amazon:ASIN')",
        ),
    ] = None,
    provider: Annotated[
        str | None,
        Query(
            description="Metadata provider: amazon, ia, marc, project_gutenberg, or json",
        ),
    ] = None,
    identifier: Annotated[
        str | None,
        Query(
            description="Identifier for the given provider",
        ),
    ] = None,
) -> dict:
    """
    Preview import metadata without saving.

    Requires admin, librarian, or super-librarian role.
    """
    return _build_preview_response(source, provider, identifier, save=False, client_ip=client_ip)


@router.post("/import/preview.json")
def import_preview_json_post(
    _: LibrarianDep,
    client_ip: ClientIpDep,
    source: Annotated[str | None, Form()] = None,
    provider: Annotated[str | None, Form()] = None,
    identifier: Annotated[str | None, Form()] = None,
    save: Annotated[bool, Form()] = False,
) -> dict:
    """
    Import metadata, optionally saving it.

    Requires admin, librarian, or super-librarian role.
    """
    return _build_preview_response(source, provider, identifier, save=save, client_ip=client_ip)
