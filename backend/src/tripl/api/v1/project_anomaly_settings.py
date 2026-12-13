import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from tripl.api.deps import EditorUserDep, SessionDep, get_editor_user
from tripl.models.domain_enums import MetricScopeType
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.schemas.anomaly_settings_dry_run import (
    AnomalySettingsDryRunJobResponse,
    AnomalySettingsDryRunRequest,
    AnomalySettingsDryRunSignalPage,
    DryRunChange,
    DryRunVerdictFilter,
)
from tripl.schemas.project_anomaly_settings import (
    AnomalyScopeOverrideListResponse,
    ProjectAnomalySettingsResponse,
    ProjectAnomalySettingsUpdate,
)
from tripl.services import (
    anomaly_settings_dry_run_service,
    audit_service,
    project_anomaly_settings_service,
)
from tripl.services.holiday_calendar import supported_countries

router = APIRouter(
    prefix="/projects/{slug}/anomaly-settings",
    tags=["anomaly-settings"],
)
_editor_required = [Depends(get_editor_user)]


@router.get("", response_model=ProjectAnomalySettingsResponse)
async def get_project_anomaly_settings(
    session: SessionDep, slug: str
) -> ProjectAnomalySettingsResponse:
    return await project_anomaly_settings_service.get_project_anomaly_settings(session, slug)


@router.get("/holiday-countries", response_model=list[str])
async def list_holiday_countries(slug: str) -> list[str]:
    """ISO 3166-1 alpha-2 codes ``holiday_country`` accepts (F18)."""
    return list(supported_countries())


@router.patch(
    "",
    response_model=ProjectAnomalySettingsResponse,
    dependencies=_editor_required,
)
async def update_project_anomaly_settings(
    session: SessionDep,
    slug: str,
    data: ProjectAnomalySettingsUpdate,
    current_user: EditorUserDep,
) -> ProjectAnomalySettings:
    updated = await project_anomaly_settings_service.update_project_anomaly_settings(
        session,
        slug,
        data,
    )
    await audit_service.record(
        session,
        user=current_user,
        action="anomaly_settings.update",
        target_type="anomaly_settings",
        target_id=None,
        project_slug=slug,
        payload=data.model_dump(exclude_unset=True),
    )
    return updated


@router.get("/scope-overrides", response_model=AnomalyScopeOverrideListResponse)
async def list_anomaly_scope_overrides(
    session: SessionDep,
    slug: str,
) -> AnomalyScopeOverrideListResponse:
    return await project_anomaly_settings_service.list_anomaly_scope_overrides(session, slug)


@router.delete("/scope-overrides/{override_id}", status_code=204)
async def delete_anomaly_scope_override(
    session: SessionDep,
    slug: str,
    override_id: uuid.UUID,
    current_user: EditorUserDep,
) -> None:
    """Undo one false-positive ratchet: the scope returns to the project setting."""
    existing = await project_anomaly_settings_service.get_anomaly_scope_override(
        session, slug, override_id
    )
    scope_name = existing.scope_name or existing.scope_ref
    await project_anomaly_settings_service.delete_anomaly_scope_override(session, slug, override_id)
    await audit_service.record(
        session,
        user=current_user,
        action="anomaly_scope_override.delete",
        target_type="anomaly_scope_override",
        target_id=override_id,
        target_name=scope_name,
        project_slug=slug,
    )


@router.post(
    "/dry-runs",
    response_model=AnomalySettingsDryRunJobResponse,
    status_code=202,
    dependencies=_editor_required,
)
async def start_anomaly_settings_dry_run(
    session: SessionDep,
    slug: str,
    data: AnomalySettingsDryRunRequest,
    current_user: EditorUserDep,
) -> AnomalySettingsDryRunJobResponse:
    """Score the last 1, 2 or 4 weeks under the saved and a draft setting; saves nothing.

    202 and the job to poll. 422 when detection is off, the project has no scan
    with an interval, the draft equals the saved settings (with overrides
    applied) or a real save would refuse it. 409, with the running job's id in
    ``detail.job_id``, while the project already has a preview pending or running.
    """
    job = await anomaly_settings_dry_run_service.start_dry_run(
        session, slug, data, requested_by=current_user.id
    )
    await audit_service.record(
        session,
        user=current_user,
        action="anomaly_settings.dry_run",
        target_type="anomaly_settings",
        target_id=job.id,
        project_slug=slug,
        payload={
            "weeks": data.weeks,
            "ignore_overrides": data.ignore_overrides,
            "draft": data.draft.model_dump(exclude_none=True),
        },
    )
    return await anomaly_settings_dry_run_service.job_response(session, job.project_id, job)


@router.get("/dry-runs/{job_id}", response_model=AnomalySettingsDryRunJobResponse)
async def get_anomaly_settings_dry_run(
    session: SessionDep, slug: str, job_id: uuid.UUID
) -> AnomalySettingsDryRunJobResponse:
    return await anomaly_settings_dry_run_service.get_dry_run(session, slug, job_id)


@router.get("/dry-runs/{job_id}/signals", response_model=AnomalySettingsDryRunSignalPage)
async def list_anomaly_settings_dry_run_signals(
    session: SessionDep,
    slug: str,
    job_id: uuid.UUID,
    change: DryRunChange | None = None,
    verdict: DryRunVerdictFilter | None = None,
    scope_type: MetricScopeType | None = None,
    planned: bool | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AnomalySettingsDryRunSignalPage:
    return await anomaly_settings_dry_run_service.list_signals(
        session,
        slug,
        job_id,
        change=change,
        verdict=verdict,
        scope_type=scope_type,
        planned=planned,
        cursor=cursor,
        limit=limit,
    )


@router.post(
    "/dry-runs/{job_id}/cancel",
    response_model=AnomalySettingsDryRunJobResponse,
    dependencies=_editor_required,
)
async def cancel_anomaly_settings_dry_run(
    session: SessionDep, slug: str, job_id: uuid.UUID
) -> AnomalySettingsDryRunJobResponse:
    """A waiting job is cancelled at once; a running one stops between scopes."""
    return await anomaly_settings_dry_run_service.cancel_dry_run(session, slug, job_id)
