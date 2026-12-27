import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.api.audit import Audit, AuditDep
from tripl.api.deps import (
    BranchIdDep,
    CurrentUserDep,
    EditorUserDep,
    OwnerUserDep,
    ProjectRoleDep,
    SessionDep,
    can_mutate_projects,
    refuse_on_public_demo,
)
from tripl.config import settings
from tripl.models.user import User
from tripl.schemas.project import (
    AnomalyResetCounts,
    DemoCancelResponse,
    DetectionResetPeriod,
    DriftResetCounts,
    ProjectCreate,
    ProjectCreateResponse,
    ProjectResponse,
    ProjectUpdate,
    VariableRetirementCounts,
    VariableRetirementRequest,
)
from tripl.services.demo import demo_service
from tripl.services.events import variable_retirement_service
from tripl.services.projects import (
    project_lookup,
    project_member_service,
    project_service,
    project_template_service,
)
from tripl.services.signals import detection_reset_service

router = APIRouter(prefix="/projects", tags=["projects"])


_DEMO_MANAGER_REQUIRED = "Only the demo creator or an owner can manage this demo"
_PROJECT_MANAGER_REQUIRED = "Only the project creator or an owner can edit this project"


async def _record_lifecycle(
    audit: Audit,
    action: str,
    *,
    project_id: uuid.UUID,
    name: str,
    slug: str,
    payload: dict[str, object] | None = None,
) -> None:
    """Record a project's create, update or delete audit row (``demo_service`` files resets).

    Takes plain values and ``project_slug``, not an ORM ``Project``, because a
    delete row is written after the project is gone. That row has a NULL
    ``project_id``, so the payload repeats ``slug`` and ``name``.
    """
    await audit(
        action,
        target_type="project",
        target_id=project_id,
        target_name=name,
        project_slug=slug,
        payload={"slug": slug, "name": name, **(payload or {})},
    )


async def _for_caller(
    session: AsyncSession, request: Request, user: User, projects: list[ProjectResponse]
) -> list[ProjectResponse]:
    """``projects`` with ``can_mutate`` and ``my_role`` for this caller (see ProjectResponse)."""
    return await project_service.with_can_mutate(
        session,
        projects,
        user,
        lambda scopes: can_mutate_projects(request, session, user, scopes),
    )


async def _one_for_caller(
    session: AsyncSession, request: Request, user: User, project: ProjectResponse
) -> ProjectResponse:
    (annotated,) = await _for_caller(session, request, user, [project])
    return annotated


def _require_demo_enabled() -> None:
    """Enforce ``demo_enabled`` on demo provisioning paths (create and reset).

    Demo delete and real project routes never call this so toggling the kill
    switch leaves existing demo deletion and real projects unaffected.
    """
    if not settings.demo_enabled:
        raise HTTPException(status_code=403, detail="Demo provisioning is disabled")


@router.get("", response_model=list[ProjectResponse])
async def list_projects(
    session: SessionDep, request: Request, current_user: CurrentUserDep
) -> list[ProjectResponse]:
    # Only the projects the caller is a member of (every project of the org for
    # an org owner/admin).
    projects = await project_service.list_projects(session, current_user)
    return await _for_caller(session, request, current_user, projects)


@router.post(
    "",
    response_model=ProjectCreateResponse,
    status_code=201,
    # Only a generated demo is zero-egress: a real project could gain Slack,
    # webhook or email destinations and send through them.
    dependencies=[Depends(refuse_on_public_demo("create projects other than demo ones"))],
)
async def create_project(
    session: SessionDep,
    request: Request,
    current_user: EditorUserDep,
    audit: AuditDep,
    data: ProjectCreate,
) -> ProjectCreateResponse:
    # Record the creator so the editor who made a project keeps control of it
    # (``project_member_service.is_member_manager``) without needing an owner for every rename.
    project = await project_service.create_project(session, data, created_by=current_user.id)
    await _record_lifecycle(
        audit,
        "project.create",
        project_id=project.id,
        name=project.name,
        slug=project.slug,
        payload=data.model_dump(),
    )
    if project.template_branch_id is not None and data.template_id is not None:
        # Audit the template's draft branch with the same action as POST /branches.
        branch_name = project_template_service.resolve_template(data.template_id).branch_name
        await audit(
            "plan_branch.create",
            target_id=project.template_branch_id,
            target_name=branch_name,
            project_slug=project.slug,
            payload={"name": branch_name, "template_id": data.template_id},
        )
    annotated = await _one_for_caller(session, request, current_user, project)
    return ProjectCreateResponse.model_validate(
        {**annotated.model_dump(), "template_branch_id": project.template_branch_id}
    )


@router.post(
    "/demo",
    response_model=ProjectResponse,
    status_code=202,
)
async def create_demo_project(
    session: SessionDep, request: Request, current_user: EditorUserDep
) -> ProjectResponse:
    """Start a demo: the response is its ``seeding`` shell; the worker seeds it.

    Poll ``GET /projects/{slug}`` until ``generation_status`` reads ``ready``
    (or ``failed``). The ``project.create`` audit row is filed by the worker
    once the demo is ready, so a cancelled or failed demo leaves none.
    """
    _require_demo_enabled()
    project = await demo_service.create_demo_project(session, created_by=current_user.id)
    return await _one_for_caller(session, request, current_user, project)


@router.post("/demo/cancel", response_model=DemoCancelResponse)
async def cancel_demo_provisioning(
    session: SessionDep, current_user: EditorUserDep
) -> DemoCancelResponse:
    """Cancel the caller's newest demo that is still being generated, if there is one.

    Works even when creating demos is disabled on this instance. A demo being
    reset is not cancelled.
    """
    return await demo_service.request_demo_cancel(session, created_by=current_user.id)


@router.post("/demo/{slug}/reset", response_model=ProjectResponse)
async def reset_demo_project(
    session: SessionDep,
    request: Request,
    current_user: EditorUserDep,
    project_role: ProjectRoleDep,
    slug: str,
) -> ProjectResponse:
    """Replace a demo with a fresh one under the same slug.

    Only its creator or an org owner or admin may do this (403 otherwise).
    Answers with the replacement's ``seeding`` shell (or the ready demo, when
    the worker was faster): poll it as after ``POST /projects/demo``.
    """
    # A reset generates the demo again, so the kill switch must gate it too. Delete
    # stays ungated so a workspace can always remove a demo it has.
    _require_demo_enabled()
    project = await project_lookup.resolve_project(session, slug)
    if not project.is_demo:
        raise HTTPException(status_code=404, detail="Demo project not found")
    project_member_service.require_member_manager(
        project_role, current_user, project, detail=_DEMO_MANAGER_REQUIRED
    )
    # ``actor`` files ``project.reset`` against the REPLACEMENT, in the commit
    # that creates it, so the row survives: the reset drops the old demo's audit
    # rows by its id, and a row filed against the project being destroyed would
    # go with them. It is also the only thing that explains why the trail below
    # it starts fresh, and it tells the seed not to file a ``project.create``.
    replacement = await demo_service.reset_demo_project(
        session, slug, created_by=current_user.id, actor=current_user
    )
    return await _one_for_caller(session, request, current_user, replacement)


@router.delete("/demo/{slug}", status_code=204)
async def delete_demo_project(
    session: SessionDep,
    current_user: EditorUserDep,
    audit: AuditDep,
    project_role: ProjectRoleDep,
    slug: str,
) -> None:
    """Delete a demo and its owned data source.

    Only its creator or an org owner or admin may do this (403 otherwise).
    """
    project = await project_lookup.resolve_project(session, slug)
    if not project.is_demo:
        raise HTTPException(status_code=404, detail="Demo project not found")
    project_member_service.require_member_manager(
        project_role, current_user, project, detail=_DEMO_MANAGER_REQUIRED
    )
    # Captured before the delete: afterwards the row is the only thing that knows
    # what the id pointed at.
    project_id, name = project.id, project.name
    await project_service.delete_project(session, slug)
    await _record_lifecycle(
        audit,
        "project.delete",
        project_id=project_id,
        name=name,
        slug=slug,
        payload={"is_demo": True},
    )


@router.get("/{slug}", response_model=ProjectResponse)
async def get_project(
    session: SessionDep,
    request: Request,
    current_user: CurrentUserDep,
    slug: str,
    branch_id: BranchIdDep,
) -> ProjectResponse:
    project = await project_service.get_project(session, slug, branch_id=branch_id)
    return await _one_for_caller(session, request, current_user, project)


@router.patch("/{slug}", response_model=ProjectResponse)
async def update_project(
    session: SessionDep,
    request: Request,
    current_user: EditorUserDep,
    audit: AuditDep,
    project_role: ProjectRoleDep,
    slug: str,
    data: ProjectUpdate,
) -> ProjectResponse:
    project = await project_lookup.resolve_project(session, slug)
    project_member_service.require_member_manager(
        project_role, current_user, project, detail=_PROJECT_MANAGER_REQUIRED
    )
    updated = await project_service.update_project(session, slug, data)
    # Audit under the post-edit slug and name. ``audit_service.list_entries``
    # filters by ``project_id`` rather than slug so pre- and post-rename rows
    # stay in one trail.
    await _record_lifecycle(
        audit,
        "project.update",
        project_id=updated.id,
        name=updated.name,
        slug=updated.slug,
        payload=data.model_dump(exclude_unset=True),
    )
    return await _one_for_caller(session, request, current_user, updated)


@router.delete("/{slug}", status_code=204)
async def delete_project(
    session: SessionDep, _current_user: OwnerUserDep, audit: AuditDep, slug: str
) -> None:
    project = await project_lookup.resolve_project(session, slug)
    # Read before the delete: afterwards this row is the only thing that knows
    # what the id pointed at.
    project_id, name = project.id, project.name
    await project_service.delete_project(session, slug)
    await _record_lifecycle(
        audit,
        "project.delete",
        project_id=project_id,
        name=name,
        slug=slug,
    )


@router.post("/{slug}/danger/reset-anomalies", response_model=AnomalyResetCounts)
async def reset_anomalies(
    session: SessionDep,
    _current_user: OwnerUserDep,
    audit: AuditDep,
    slug: str,
    period: DetectionResetPeriod,
) -> AnomalyResetCounts:
    """Clear the project's anomalies and breakdown anomalies in the period.

    Requires an org owner or admin browser session.
    Destructive and irreversible. Derived monitoring signals disappear with the
    anomalies they are computed from. ``dry_run`` only counts.
    """
    project = await project_lookup.resolve_project(session, slug)
    counts = await detection_reset_service.reset_project_anomalies(
        session,
        project.id,
        before=period.before,
        after=period.after,
        dry_run=period.dry_run,
    )
    if not period.dry_run:
        await audit(
            "project.reset_anomalies",
            project,
            project=project,
            payload={"before": period.before, "after": period.after, "counts": counts},
        )
    return AnomalyResetCounts(**counts)


@router.post("/{slug}/danger/reset-drifts", response_model=DriftResetCounts)
async def reset_drifts(
    session: SessionDep,
    _current_user: OwnerUserDep,
    audit: AuditDep,
    slug: str,
    period: DetectionResetPeriod,
) -> DriftResetCounts:
    """Clear the project's schema and distribution drifts in the period.

    Requires an org owner or admin browser session.
    Destructive and irreversible. ``dry_run`` only counts.
    """
    project = await project_lookup.resolve_project(session, slug)
    counts = await detection_reset_service.reset_project_drifts(
        session,
        project.id,
        before=period.before,
        after=period.after,
        dry_run=period.dry_run,
    )
    if not period.dry_run:
        await audit(
            "project.reset_drifts",
            project,
            project=project,
            payload={"before": period.before, "after": period.after, "counts": counts},
        )
    return DriftResetCounts(**counts)


@router.post(
    "/{slug}/danger/retire-unused-variables",
    response_model=VariableRetirementCounts,
)
async def retire_unused_variables(
    session: SessionDep,
    _current_user: OwnerUserDep,
    audit: AuditDep,
    slug: str,
    branch_id: BranchIdDep,
    data: VariableRetirementRequest,
) -> VariableRetirementCounts:
    """Retire unused scan-created properties on one branch (org owner or admin, browser session).

    ``mode`` ``delete`` removes them. ``exclude`` keeps them but hides them from
    scans, so the next scan does not create them again. A property is kept when a
    person edited it, an event field or meta value uses it, or it has observed
    values, drifts or overrides. ``dry_run`` defaults to true and only counts.
    """
    project = await project_lookup.resolve_project(session, slug)
    counts = await variable_retirement_service.retire_unused_variables(
        session,
        project_id=project.id,
        branch_id=branch_id,
        slug=slug,
        mode=data.mode,
        dry_run=data.dry_run,
    )
    if not data.dry_run:
        await audit(
            "project.retire_unused_variables",
            project,
            project=project,
            payload={"mode": data.mode, "counts": counts},
        )
    return VariableRetirementCounts(**counts)
