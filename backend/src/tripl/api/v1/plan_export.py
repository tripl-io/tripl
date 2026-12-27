"""Plan export route: export a plan as JSON Schema or a codegen model.

Read-only (viewers and ``read``-scope API keys allowed; non-members get 404).
Supports ``?branch=`` (including merged/closed branches) and
``?merge_with_main=true`` (branch merged into current main, read-only).
Archived events are omitted; deprecated events are flagged.
"""

from typing import Annotated

from fastapi import APIRouter, Query

from tripl.api.deps import BranchIdDep, MergeWithMainDep, SessionDep
from tripl.schemas.plan_export import (
    PlanExportCodegenModel,
    PlanExportFormat,
    PlanExportJsonSchemaBundle,
)
from tripl.services.plan import plan_export_service
from tripl.services.projects.project_lookup import resolve_project_id

router = APIRouter(prefix="/projects/{slug}", tags=["plan-export"])


@router.get(
    "/plan/export",
    response_model=PlanExportJsonSchemaBundle | PlanExportCodegenModel,
)
async def export_plan(
    session: SessionDep,
    slug: str,
    branch_id: BranchIdDep,
    export_format: Annotated[
        PlanExportFormat,
        Query(
            alias="format",
            description=(
                "``jsonschema``: one JSON Schema (draft 2020-12) per event. "
                "``codegen_model``: the plan shaped for ``tripl codegen``."
            ),
        ),
    ] = "jsonschema",
    merge_with_main: MergeWithMainDep = False,
) -> PlanExportJsonSchemaBundle | PlanExportCodegenModel:
    """Export main (or ``?branch=``) deterministically as JSON Schema or codegen model.

    Read-only; includes plan revision, branch, and content hash. With
    ``merge_with_main=true``, reports merge status and conflicting fields.
    """
    project_id = await resolve_project_id(session, slug)
    return await plan_export_service.export_plan(
        session,
        project_id=project_id,
        branch_id=branch_id,
        export_format=export_format,
        merge_with_main=merge_with_main,
    )
