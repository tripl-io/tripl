import logging
import uuid
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import cache
from tripl.core.bucketing import floor_to_bucket, to_utc
from tripl.core.json_string_columns import (
    check_json_string_columns_roles,
    check_json_string_db_type,
)
from tripl.core.scan_setup_preset import (
    PRESET_EVENT_TYPE_NAME,
    apply_setup_preset,
    is_event_properties_preset,
)
from tripl.models.data_source import DEMO_DB_TYPES, DataSource
from tripl.models.event_type import EventType
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_dry_run_job import ScanDryRunJob
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.models.scan_preview_job import ScanPreviewJob
from tripl.schemas.scan_config import (
    ScanConfigCreate,
    ScanConfigPreviewRequest,
    ScanConfigUpdate,
    ScanDryRunRequest,
    ScanMetricsReplayRequest,
    check_replay_chunk_against_interval,
    check_scalar_columns_unreserved,
)
from tripl.services.plan_branch_service import resolve_branch_id
from tripl.services.project_lookup import resolve_project_id
from tripl.services.search_service import reindex_main_branch
from tripl.worker.queue import cancel_queued_job, enqueue_in_tx

logger = logging.getLogger(__name__)


async def _refresh_after_config_write(
    session: AsyncSession, project_id: uuid.UUID, slug: str
) -> None:
    """Reindex main for the scan config just written and drop the event type list.

    The event type list carries each type's resolved ``event_name_format``, so a
    scan config edit changes that response too.
    """
    await reindex_main_branch(session, project_id, slug=slug)
    await cache.delete(cache.key_event_types_list(project_id))


async def _verify_data_source(
    session: AsyncSession, ds_id: uuid.UUID, project_id: uuid.UUID | None = None
) -> DataSource:
    query = select(DataSource).where(DataSource.id == ds_id)
    if project_id is not None:
        # Another organization's warehouse does not exist for this project: the
        # same 404 an unknown id gets, so an id cannot be probed across orgs.
        query = query.where(
            DataSource.organization_id
            == select(Project.organization_id).where(Project.id == project_id).scalar_subquery()
        )
    result = await session.execute(query)
    ds = result.scalar_one_or_none()
    if ds is None:
        raise HTTPException(status_code=404, detail="Data source not found")
    # A demo source (the shared demo warehouse, or a legacy synthetic one)
    # belongs to exactly one demo project and must never be selected by any other
    # project — that is how an ordinary project is kept from pointing a
    # scan/preview at demo data. Identity is db_type + project ownership, never
    # slug/host/name.
    if ds.db_type in DEMO_DB_TYPES and project_id is not None and ds.project_id != project_id:
        raise HTTPException(
            status_code=422,
            detail="Demo data sources belong to their demo project and cannot be selected here.",
        )
    return ds


def _verify_json_string_db_type(ds: DataSource, json_string_columns: list[str]) -> None:
    """422 when a scan asks a data source that cannot parse text to parse it."""
    try:
        check_json_string_db_type(ds.db_type, json_string_columns)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


async def _verify_main_event_type(
    session: AsyncSession, project_id: uuid.UUID, event_type_id: uuid.UUID | None
) -> None:
    if event_type_id is None:
        return
    main_branch_id = await resolve_branch_id(session, project_id, None)
    event_type = await session.scalar(
        select(EventType.id).where(
            EventType.id == event_type_id,
            EventType.project_id == project_id,
            EventType.branch_id == main_branch_id,
        )
    )
    if event_type is None:
        raise HTTPException(
            status_code=422, detail="event_type_id must belong to this project's main branch"
        )


async def _ensure_preset_event_type(
    session: AsyncSession, project_id: uuid.UUID
) -> tuple[uuid.UUID, bool]:
    """The event type a preset scan with none chosen files its events under.

    Found by name on the main plan, or created there, so the saved config is an
    ordinary single-event-type config and every run, collection, replay and dry
    run takes the path it already takes. The worker ensures the preset's two
    fields on it at run time (``worker.utils.scan_preset``), where the columns'
    warehouse types are known.

    Returns ``(id, created)``; a caller that created it busts the event type
    caches once its commit has landed (``_bust_event_type_caches``).
    """
    main_branch_id = await resolve_branch_id(session, project_id, None)
    existing = await session.scalar(
        select(EventType.id).where(
            EventType.project_id == project_id,
            EventType.branch_id == main_branch_id,
            EventType.name == PRESET_EVENT_TYPE_NAME,
        )
    )
    if existing is not None:
        return existing, False
    event_type = EventType(
        project_id=project_id,
        branch_id=main_branch_id,
        name=PRESET_EVENT_TYPE_NAME,
        display_name=PRESET_EVENT_TYPE_NAME,
        description="Created for an Event + properties scan",
    )
    session.add(event_type)
    await session.flush()
    return event_type.id, True


async def _bust_event_type_caches(project_id: uuid.UUID) -> None:
    await cache.delete_prefix(cache.prefix_event_types(project_id))
    # Event types feed the projects page's summary counts.
    await cache.delete_prefix(cache.prefix_projects())


async def _reject_duplicate_name(
    session: AsyncSession,
    data_source_id: uuid.UUID,
    name: str,
    *,
    exclude_scan_id: uuid.UUID | None = None,
) -> None:
    query = select(ScanConfig.id).where(
        ScanConfig.data_source_id == data_source_id, ScanConfig.name == name
    )
    if exclude_scan_id is not None:
        query = query.where(ScanConfig.id != exclude_scan_id)
    if await session.scalar(query) is not None:
        raise HTTPException(status_code=409, detail="Scan config with this name already exists")


async def list_scan_configs(session: AsyncSession, slug: str) -> list[ScanConfig]:
    project_id = await resolve_project_id(session, slug)
    result = await session.execute(
        select(ScanConfig)
        .where(ScanConfig.project_id == project_id)
        .order_by(ScanConfig.created_at.desc())
    )
    return list(result.scalars().all())


async def get_scan_config(session: AsyncSession, slug: str, scan_id: uuid.UUID) -> ScanConfig:
    project_id = await resolve_project_id(session, slug)
    result = await session.execute(
        select(ScanConfig).where(ScanConfig.id == scan_id, ScanConfig.project_id == project_id)
    )
    config = result.scalar_one_or_none()
    if config is None:
        raise HTTPException(status_code=404, detail="Scan config not found")
    return config


async def create_scan_config(
    session: AsyncSession, slug: str, data: ScanConfigCreate
) -> ScanConfig:
    project_id = await resolve_project_id(session, slug)
    ds = await _verify_data_source(session, data.data_source_id, project_id)
    _verify_json_string_db_type(ds, data.json_string_columns)
    await _verify_main_event_type(session, project_id, data.event_type_id)
    await _reject_duplicate_name(session, data.data_source_id, data.name)

    payload = data.model_dump()
    created_event_type = False
    if is_event_properties_preset(data.setup_preset) and data.event_type_id is None:
        payload["event_type_id"], created_event_type = await _ensure_preset_event_type(
            session, project_id
        )
    project_keep_releases = (
        await session.execute(
            select(Project.app_version_keep_releases).where(Project.id == project_id)
        )
    ).scalar_one()
    payload["app_version_keep_releases"] = (
        project_keep_releases if payload.get("app_version_column") else None
    )
    config = ScanConfig(project_id=project_id, **payload)
    session.add(config)
    await session.commit()
    await session.refresh(config)
    if created_event_type:
        await _bust_event_type_caches(project_id)
    await _refresh_after_config_write(session, project_id, slug)
    return config


async def update_scan_config(
    session: AsyncSession,
    slug: str,
    scan_id: uuid.UUID,
    data: ScanConfigUpdate,
) -> ScanConfig:
    config = await get_scan_config(session, slug, scan_id)
    update_dict = data.model_dump(exclude_unset=True)
    await _verify_main_event_type(
        session, config.project_id, update_dict.get("event_type_id", config.event_type_id)
    )
    if "name" in update_dict:
        await _reject_duplicate_name(
            session, config.data_source_id, update_dict["name"], exclude_scan_id=config.id
        )
    project_keep_releases = (
        await session.execute(
            select(Project.app_version_keep_releases).where(Project.id == config.project_id)
        )
    ).scalar_one()
    resulting_app_version_column = update_dict.get("app_version_column", config.app_version_column)
    update_dict["app_version_keep_releases"] = (
        project_keep_releases if resulting_app_version_column else None
    )
    # PATCH semantics: merge the partial payload onto the live config first so
    # cross-field checks see the post-update state, not just the diff.
    try:
        merged = {
            key: update_dict.get(key, getattr(config, key))
            for key in (
                "setup_preset",
                "event_name_column",
                "properties_column",
                "event_type_column",
                "event_name_format",
                "json_value_paths",
                "event_group_rules",
                "time_column",
                "app_version_column",
                "platform_column",
            )
        }
        # Before the column checks: the preset decides the event type column.
        update_dict.update(apply_setup_preset(merged, explicit=update_dict.keys()))
        check_scalar_columns_unreserved(
            metric_breakdown_columns=update_dict.get(
                "metric_breakdown_columns", config.metric_breakdown_columns
            )
            or [],
            distribution_drift_fields=update_dict.get(
                "distribution_drift_fields", config.distribution_drift_fields
            )
            or [],
            event_type_column=update_dict.get("event_type_column", config.event_type_column),
            time_column=update_dict.get("time_column", config.time_column),
            app_version_column=update_dict.get("app_version_column", config.app_version_column),
            platform_column=update_dict.get("platform_column", config.platform_column),
        )
        check_json_string_columns_roles(
            update_dict.get("json_string_columns", config.json_string_columns) or [],
            event_type_column=update_dict.get("event_type_column", config.event_type_column),
            time_column=update_dict.get("time_column", config.time_column),
            app_version_column=update_dict.get("app_version_column", config.app_version_column),
            platform_column=update_dict.get("platform_column", config.platform_column),
            event_name_column=update_dict.get("event_name_column", config.event_name_column),
            metric_breakdown_columns=update_dict.get(
                "metric_breakdown_columns", config.metric_breakdown_columns
            )
            or [],
            distribution_drift_fields=update_dict.get(
                "distribution_drift_fields", config.distribution_drift_fields
            )
            or [],
        )
        check_replay_chunk_against_interval(
            interval=update_dict.get("interval", config.interval),
            replay_chunk_interval=update_dict.get(
                "replay_chunk_interval", config.replay_chunk_interval
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if update_dict.get("json_string_columns"):
        ds = await session.get(DataSource, config.data_source_id)
        if ds is not None:
            _verify_json_string_db_type(ds, update_dict["json_string_columns"])

    created_event_type = False
    if (
        is_event_properties_preset(update_dict.get("setup_preset", config.setup_preset))
        and update_dict.get("event_type_id", config.event_type_id) is None
    ):
        update_dict["event_type_id"], created_event_type = await _ensure_preset_event_type(
            session, config.project_id
        )

    # A non-null column: an explicit null means "leave it", not "clear it".
    if "auto_create_events" in update_dict and update_dict["auto_create_events"] is None:
        del update_dict["auto_create_events"]
    if "interval" in update_dict and update_dict["interval"] != config.interval:
        # The old grid's buckets stay stored; the detector reads history from here.
        config.interval_changed_at = datetime.now(UTC)
    for key, value in update_dict.items():
        setattr(config, key, value)
    await session.commit()
    await session.refresh(config)
    if created_event_type:
        await _bust_event_type_caches(config.project_id)
    await _refresh_after_config_write(session, config.project_id, slug)
    return config


async def trigger_event_groups_apply(
    session: AsyncSession,
    slug: str,
    scan_id: uuid.UUID,
) -> ScanJob:
    config = await get_scan_config(session, slug, scan_id)
    if not config.event_group_rules:
        raise HTTPException(status_code=400, detail="Scan config has no event group rules")
    await _reject_if_already_running(session, config.id)

    from tripl.worker.tasks.scan import apply_event_groups

    job = ScanJob(
        scan_config_id=config.id,
        status=ScanJobStatus.pending.value,
    )
    session.add(job)
    await session.flush()
    try:
        enqueued = await enqueue_in_tx(
            session,
            apply_event_groups,
            str(config.id),
            str(job.id),
            organization_id=await _project_org_id(session, config.project_id),
        )
        job.celery_task_id = enqueued.id
    except Exception:  # noqa: BLE001
        job.status = ScanJobStatus.failed.value
        job.error_message = "Failed to dispatch task to worker (broker unavailable)"
        await session.commit()
        await session.refresh(job)
        return job
    await session.commit()
    await session.refresh(job)
    return job


async def trigger_preview(
    session: AsyncSession,
    slug: str,
    data: ScanConfigPreviewRequest,
) -> ScanPreviewJob:
    """Create a ScanPreviewJob for an unsaved draft and dispatch the worker task.

    Preview queries the warehouse and can exceed the gateway timeout, so the
    work runs in the worker; the client polls ``get_preview_job`` for the result.
    """
    project_id = await resolve_project_id(session, slug)
    ds = await _verify_data_source(session, data.data_source_id, project_id)
    _verify_json_string_db_type(ds, data.json_string_columns)

    from tripl.worker.tasks.scan import preview_scan_config_async

    job = ScanPreviewJob(
        project_id=project_id,
        data_source_id=data.data_source_id,
        base_query=data.base_query,
        json_value_paths=data.json_value_paths,
        row_limit=data.limit,
        time_column=data.time_column,
        scan_lookback_hours=data.scan_lookback_hours,
        include_json_paths=data.include_json_paths,
        event_name_column=data.event_name_column,
        properties_column=data.properties_column,
        json_string_columns=list(data.json_string_columns),
        status=ScanJobStatus.pending.value,
    )
    session.add(job)
    await session.flush()
    try:
        await enqueue_in_tx(
            session,
            preview_scan_config_async,
            str(job.id),
            organization_id=await _project_org_id(session, project_id),
        )
    except Exception:  # noqa: BLE001
        job.status = ScanJobStatus.failed.value
        job.error_message = "Failed to dispatch task to worker (broker unavailable)"
        await session.commit()
        await session.refresh(job)
        return job
    await session.commit()
    await session.refresh(job)
    return job


async def get_preview_job(
    session: AsyncSession,
    slug: str,
    job_id: uuid.UUID,
) -> ScanPreviewJob:
    project_id = await resolve_project_id(session, slug)
    result = await session.execute(
        select(ScanPreviewJob).where(
            ScanPreviewJob.id == job_id,
            ScanPreviewJob.project_id == project_id,
        )
    )
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail="Scan preview job not found")
    return job


async def trigger_dry_run(
    session: AsyncSession,
    slug: str,
    data: ScanDryRunRequest,
) -> ScanDryRunJob:
    """Create a ScanDryRunJob and dispatch the worker task.

    A dry-run runs the same ``GROUP BY ALL`` a real scan runs, so it is strictly
    slower than the preview that already needed a worker job — hence 202 + poll
    rather than an in-request answer.
    """
    project_id = await resolve_project_id(session, slug)

    if data.scan_config_id is not None:
        # Saved-config path. Scoping the config to the project is the check that
        # keeps a dry-run from executing another project's SQL.
        config = await get_scan_config(session, slug, data.scan_config_id)
        await _verify_main_event_type(session, project_id, config.event_type_id)
        job = ScanDryRunJob(
            project_id=project_id,
            scan_config_id=config.id,
            sample_row_limit=data.sample_row_limit,
            status=ScanJobStatus.pending.value,
        )
    elif data.data_source_id is None or not data.base_query:
        # Unreachable through the API — ``ScanDryRunRequest.validate_target``
        # already rejects this as 422. Spelled as a real check rather than an
        # ``assert`` so it survives ``python -O`` and so a future direct caller
        # gets an error instead of a NULL base_query reaching the worker.
        raise HTTPException(
            status_code=422,
            detail="either scan_config_id, or both data_source_id and base_query, must be provided",
        )
    else:
        ds = await _verify_data_source(session, data.data_source_id, project_id)
        _verify_json_string_db_type(ds, data.json_string_columns)
        await _verify_main_event_type(session, project_id, data.event_type_id)
        job = ScanDryRunJob(
            project_id=project_id,
            data_source_id=data.data_source_id,
            base_query=data.base_query,
            event_type_id=data.event_type_id,
            event_type_column=data.event_type_column,
            time_column=data.time_column,
            event_name_format=data.event_name_format,
            event_group_rules=[rule.model_dump() for rule in data.event_group_rules],
            json_value_paths=list(data.json_value_paths),
            setup_preset=data.setup_preset,
            event_name_column=data.event_name_column,
            properties_column=data.properties_column,
            json_string_columns=list(data.json_string_columns),
            cardinality_threshold=data.cardinality_threshold,
            app_version_column=data.app_version_column,
            platform_column=data.platform_column,
            scan_lookback_hours=data.scan_lookback_hours,
            auto_create_events=data.auto_create_events,
            sample_row_limit=data.sample_row_limit,
            status=ScanJobStatus.pending.value,
        )

    from tripl.worker.tasks.scan_dry_run import dry_run_scan_config_async

    session.add(job)
    await session.flush()
    try:
        await enqueue_in_tx(
            session,
            dry_run_scan_config_async,
            str(job.id),
            organization_id=await _project_org_id(session, project_id),
        )
    except Exception:  # noqa: BLE001
        job.status = ScanJobStatus.failed.value
        job.error_message = "Failed to dispatch task to worker (broker unavailable)"
        await session.commit()
        await session.refresh(job)
        return job
    await session.commit()
    await session.refresh(job)
    return job


async def get_dry_run_job(
    session: AsyncSession,
    slug: str,
    job_id: uuid.UUID,
) -> ScanDryRunJob:
    project_id = await resolve_project_id(session, slug)
    result = await session.execute(
        select(ScanDryRunJob).where(
            ScanDryRunJob.id == job_id,
            ScanDryRunJob.project_id == project_id,
        )
    )
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail="Scan dry-run job not found")
    return job


async def delete_scan_config(session: AsyncSession, slug: str, scan_id: uuid.UUID) -> None:
    from tripl.services._alerting_destinations import disable_rules_bound_to_scan

    config = await get_scan_config(session, slug, scan_id)
    project_id = config.project_id
    await disable_rules_bound_to_scan(session, scan_id)
    await session.delete(config)
    await session.commit()
    # Covers both document kinds this delete moved: the scan_config row is gone,
    # and every alert_rule that was narrowed to it lost its subtitle above.
    await _refresh_after_config_write(session, project_id, slug)


async def _reject_if_already_running(session: AsyncSession, scan_config_id: uuid.UUID) -> None:
    """409 rather than a second collection over the same metric windows.

    Locks the ScanConfig row until the caller commits its ScanJob, so two
    concurrent triggers cannot both see "no live job".

    The scheduler already skips dispatch while a live job exists
    (worker/tasks/metrics/schedule.py), but the manual trigger had no guard at
    all: a double-click, or Run pressed during the hourly run, started a second
    scan on the same config. Collection deletes a chunk window and rewrites it,
    so two interleaved runs lose rows.

    "Live" uses the same staleness rule as the scheduler: a job whose newest
    activity marker is older than STALE_ACTIVE_SCAN_JOB_TIMEOUT is a corpse the
    reaper will clear, and must not block a new run forever.
    """
    from tripl.services import demo_history_service
    from tripl.worker.tasks.metrics._helpers import STALE_ACTIVE_SCAN_JOB_TIMEOUT

    project_id = await session.scalar(
        select(ScanConfig.project_id)
        .where(ScanConfig.id == scan_config_id)
        # FOR NO KEY UPDATE: rows referencing the config can still be inserted.
        .with_for_update(key_share=True)
    )
    # A demo's history fill replays this config job after job; a run between
    # two of them would interleave with the next one the same way.
    if project_id is not None and await demo_history_service.fill_in_progress(session, project_id):
        raise HTTPException(
            status_code=409,
            detail="This demo is still filling in its history. Try again in a few minutes.",
        )

    now = datetime.now(UTC)
    active = (
        await session.execute(
            select(ScanJob).where(
                ScanJob.scan_config_id == scan_config_id,
                ScanJob.status.in_((ScanJobStatus.pending.value, ScanJobStatus.running.value)),
            )
        )
    ).scalars()
    for job in active:
        markers = [m for m in (job.updated_at, job.started_at, job.created_at) if m is not None]
        if not markers:
            continue
        latest = max(to_utc(m) for m in markers)
        if now - latest < STALE_ACTIVE_SCAN_JOB_TIMEOUT:
            raise HTTPException(
                status_code=409,
                detail="A scan is already running for this configuration.",
            )


async def _project_org_id(session: AsyncSession, project_id: uuid.UUID) -> uuid.UUID | None:
    from tripl.models.project import Project

    return await session.scalar(select(Project.organization_id).where(Project.id == project_id))


async def trigger_scan(session: AsyncSession, slug: str, scan_id: uuid.UUID) -> ScanJob:
    """Create a ScanJob and enqueue its worker task atomically."""
    config = await get_scan_config(session, slug, scan_id)
    await _reject_if_already_running(session, config.id)

    from tripl.worker.tasks.scan import run_scan

    job = ScanJob(
        scan_config_id=config.id,
        status=ScanJobStatus.pending.value,
    )
    session.add(job)
    await session.flush()
    try:
        enqueued = await enqueue_in_tx(
            session,
            run_scan,
            str(config.id),
            str(job.id),
            organization_id=await _project_org_id(session, config.project_id),
        )
        job.celery_task_id = enqueued.id
    except Exception:  # noqa: BLE001
        job.status = ScanJobStatus.failed.value
        job.error_message = "Failed to dispatch task to worker (broker unavailable)"
        await session.commit()
        await session.refresh(job)
        return job
    await session.commit()
    await session.refresh(job)
    return job


async def trigger_metrics_replay(
    session: AsyncSession,
    slug: str,
    scan_id: uuid.UUID,
    data: ScanMetricsReplayRequest,
) -> ScanJob:
    """Create a ScanJob and dispatch metrics collection for an explicit window."""
    config = await get_scan_config(session, slug, scan_id)
    if not config.time_column or not config.interval:
        raise HTTPException(
            status_code=400,
            detail="Scan config requires time_column and interval to replay metrics",
        )
    await _reject_if_already_running(session, config.id)

    # The worker refuses a period reaching into the interval that is still
    # filling — it holds no complete bucket to replay — and it refuses it AFTER
    # the job exists, so the caller got a 201 and then an unexplained failed run.
    # Answer it here instead, before any ScanJob row is created. This is the same
    # boundary the worker computes: ``_floor_to_interval`` is
    # ``floor_to_bucket``'s grid, and the worker's ``now`` is never earlier than
    # this one, so a window accepted here cannot be refused there.
    latest_complete = floor_to_bucket(datetime.now(UTC), config.interval)
    if data.time_to > latest_complete:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Replay period must end at or before {latest_complete:%Y-%m-%d %H:%M} UTC: "
                f"the current {config.interval} interval has not finished, so it holds no "
                f"complete bucket to replay."
            ),
        )

    from tripl.worker.tasks.metrics import collect_metrics

    job = ScanJob(
        scan_config_id=config.id,
        status=ScanJobStatus.pending.value,
    )
    session.add(job)
    await session.flush()
    try:
        enqueued = await enqueue_in_tx(
            session,
            collect_metrics,
            str(config.id),
            str(job.id),
            data.time_from.isoformat(),
            data.time_to.isoformat(),
            organization_id=await _project_org_id(session, config.project_id),
        )
        job.celery_task_id = enqueued.id
    except Exception:  # noqa: BLE001
        job.status = ScanJobStatus.failed.value
        job.error_message = "Failed to dispatch task to worker (broker unavailable)"
        await session.commit()
        await session.refresh(job)
        return job
    await session.commit()
    await session.refresh(job)
    return job


async def list_scan_jobs(
    session: AsyncSession,
    slug: str,
    scan_id: uuid.UUID,
    *,
    limit: int = 50,
) -> list[ScanJob]:
    """Newest jobs first. Capped — see the route docstring."""
    await get_scan_config(session, slug, scan_id)
    result = await session.execute(
        select(ScanJob)
        .where(ScanJob.scan_config_id == scan_id)
        .order_by(ScanJob.created_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def get_scan_job(
    session: AsyncSession,
    slug: str,
    scan_id: uuid.UUID,
    job_id: uuid.UUID,
) -> ScanJob:
    await get_scan_config(session, slug, scan_id)
    result = await session.execute(
        select(ScanJob).where(ScanJob.id == job_id, ScanJob.scan_config_id == scan_id)
    )
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail="Scan job not found")
    return job


async def cancel_scan_job(
    session: AsyncSession,
    slug: str,
    scan_id: uuid.UUID,
    job_id: uuid.UUID,
) -> ScanJob:
    """Cancel an active (pending/running) scan job.

    Marks the job ``cancelled`` and best-effort cancels the queued job. A
    running task is not killed; it stops cooperatively at its next checkpoint,
    and every scan task has one: a metrics collection or replay polls this status
    at each chunk boundary and keeps the points it already wrote, while a catalog
    run or an event-group apply looks once, immediately before the commit that
    makes its work durable — stopped THERE it rolls the whole generation back and
    writes nothing at all.

    How much work survives therefore depends on when the stop lands; what does
    not depend on it is the status. A catalog run stopped after that commit still
    finishes its variable sweep and its reindex, and their output stays, but every
    scan task re-reads the row through the database before its closing write and
    leaves a terminal status alone. So the job stays ``cancelled`` — it never
    turns itself back into ``completed``, and never overwrites the cancellation
    with the ``failed`` of an error the cancel itself provoked.
    """
    job = await get_scan_job(session, slug, scan_id, job_id)
    if job.status not in (ScanJobStatus.pending.value, ScanJobStatus.running.value):
        raise HTTPException(
            status_code=409,
            detail=f"Scan job is not active (status: {job.status})",
        )

    if job.celery_task_id:
        await cancel_queued_job(session, job.celery_task_id)

    job.status = ScanJobStatus.cancelled.value
    job.completed_at = datetime.now(UTC)
    job.error_message = "Cancelled by user"
    await session.commit()
    await session.refresh(job)
    return job
