"""FastAPI routers for the Imports v1 APIs under ``/api/import``.

One aggregator :data:`router` mounts the per-resource sub-routers (Patches,
Projects, Batches); each keeps its own full ``/api/import/...`` paths, so no
prefix is added here. :class:`ImportsProblem` and :func:`imports_problem_handler`
are re-exported for app-level exception-handler registration.
"""

from fastapi import APIRouter

from openlibrary.fastapi.imports.batches import router as batches_router
from openlibrary.fastapi.imports.errors import ImportsProblem, imports_problem_handler
from openlibrary.fastapi.imports.patches import router as patches_router
from openlibrary.fastapi.imports.projects import router as projects_router

router = APIRouter()
router.include_router(patches_router)
router.include_router(projects_router)
router.include_router(batches_router)

__all__ = ["ImportsProblem", "imports_problem_handler", "router"]
