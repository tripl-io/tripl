"""Built-in project templates.

Mounted at ``/project-templates`` (not ``/projects/templates``) to avoid
colliding with ``GET /projects/{slug}``. Authenticated and not project-scoped.
"""

from fastapi import APIRouter

from tripl.api.deps import CurrentUserDep
from tripl.schemas.project_template import ProjectTemplateSummary
from tripl.services.projects import project_template_service

router = APIRouter(prefix="/project-templates", tags=["project-templates"])


@router.get("", response_model=list[ProjectTemplateSummary])
async def list_project_templates(_current_user: CurrentUserDep) -> list[ProjectTemplateSummary]:
    return project_template_service.list_template_summaries()
