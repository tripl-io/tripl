"""Importing a tracking plan from a CSV file.

Both routes take the file's text. The preview writes nothing and lists what the
apply would create, update or skip, with every row error and its line; the
apply refuses a file with any error and otherwise writes it in one transaction.
Both need an editing role, like every other plan write; ``?branch=`` imports
into a plan branch instead of main.
"""

from fastapi import APIRouter

from tripl.api.deps import BranchIdDep, EditorUserDep, SessionDep
from tripl.schemas.plan_import import PlanCsvImportRequest, PlanCsvPreview
from tripl.services import audit_service, plan_import_service

router = APIRouter(prefix="/projects/{slug}/plan/import-csv", tags=["plan-import"])


@router.post("/preview", response_model=PlanCsvPreview)
async def preview_plan_csv(
    session: SessionDep,
    slug: str,
    data: PlanCsvImportRequest,
    branch_id: BranchIdDep,
    _: EditorUserDep,
) -> PlanCsvPreview:
    return await plan_import_service.preview_plan_csv(session, slug, data.csv, branch_id)


@router.post("", response_model=PlanCsvPreview)
async def apply_plan_csv(
    session: SessionDep,
    slug: str,
    data: PlanCsvImportRequest,
    branch_id: BranchIdDep,
    current_user: EditorUserDep,
) -> PlanCsvPreview:
    result = await plan_import_service.apply_plan_csv(
        session, slug, data.csv, branch_id, user_id=current_user.id
    )
    await audit_service.record(
        session,
        user=current_user,
        action="plan.csv_import",
        target_type="project",
        target_id=None,
        project_slug=slug,
        payload={
            "rows": result.rows,
            "created": result.counts.create,
            "updated": result.counts.update,
            "skipped": result.counts.skip,
        },
    )
    return result
