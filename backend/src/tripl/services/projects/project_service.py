import math
import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import case, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import cache, realtime
from tripl.context import require_org_id
from tripl.core.analyzers.anomaly_detector import (
    SCOPE_PROJECT_TOTAL,
)
from tripl.models.alert_delivery import AlertDelivery, AlertDeliveryStatus
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_state import AlertRuleState
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import MetricScopeType, ProjectGenerationStatus
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.plan_branch import BranchKind, PlanBranch
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.models.user import User
from tripl.models.variable import Variable
from tripl.schemas.project import (
    ProjectCreate,
    ProjectCreateResponse,
    ProjectLatestScanJob,
    ProjectLatestSignal,
    ProjectResponse,
    ProjectSummary,
    ProjectUpdate,
    reject_reserved_slug,
)
from tripl.services.alerting import alerting_deliveries
from tripl.services.alerting.monitor_state_intervals import load_monitor_state_intervals
from tripl.services.demo import demo_status
from tripl.services.metrics.metrics_insights_service import open_metric_signals
from tripl.services.plan import plan_branch_lookup
from tripl.services.projects import project_template_service
from tripl.services.projects.project_access import (
    ProjectMutationScope,
    member_project_ids,
    member_roles,
)
from tripl.services.projects.project_lookup import project_slug_taken, resolve_project
from tripl.services.projects.project_member_service import grant_membership
from tripl.services.search import search_service
from tripl.services.signals import project_anomaly_settings_service, signal_triage_service
from tripl.services.signals.annotation_scope_names import PROJECT_TOTAL_NAME
from tripl.services.signals.monitoring_utils import (
    summarize_monitor_states,
)
from tripl.services.signals.open_signals import (
    SCAN_SCOPES,
    open_counted_scan_signals,
    open_property_drift_counts,
    signal_key,
)
from tripl.services.signals.signal_magnitude import is_significant_signal


async def _get_project_summaries(
    session: AsyncSession,
    project_ids: list[uuid.UUID],
    *,
    branch_id: uuid.UUID | None = None,
) -> dict[uuid.UUID, ProjectSummary]:
    """Compute per-project summary counts for sidebar badges and Overview.

    ``branch_id`` scopes plan counters (event types, events, variables) to one
    branch instead of ``main``; non-plan counters ignore it. Callers pass
    ``branch_id`` only for a single project after validating branch ownership.
    """
    summaries = {project_id: ProjectSummary() for project_id in project_ids}
    if not project_ids:
        return summaries

    # Scope plan counters to ``main`` (or ``branch_id``) because working
    # branches deep-copy rows into the same tables; counting by ``project_id``
    # alone multiplies totals by open branches. Non-plan tables are unbranched.
    plan_branch_ids = (
        select(PlanBranch.id).where(
            PlanBranch.project_id.in_(project_ids),
            PlanBranch.kind == BranchKind.main.value,
        )
        if branch_id is None
        else select(PlanBranch.id).where(
            PlanBranch.project_id.in_(project_ids),
            PlanBranch.id == branch_id,
        )
    )

    event_type_rows = await session.execute(
        select(EventType.project_id, func.count(EventType.id))
        .where(
            EventType.project_id.in_(project_ids),
            EventType.branch_id.in_(plan_branch_ids),
        )
        .group_by(EventType.project_id)
    )
    for project_id, event_type_count in event_type_rows.all():
        summaries[project_id].event_type_count = int(event_type_count or 0)

    event_rows = await session.execute(
        select(
            Event.project_id,
            func.count(Event.id),
            func.sum(case((Event.status != "archived", 1), else_=0)),
            func.sum(
                case(
                    (Event.status.in_(["implemented", "live"]), 1),
                    else_=0,
                )
            ),
            func.sum(case((Event.status == "in_review", 1), else_=0)),
            func.sum(case((Event.status == "archived", 1), else_=0)),
        )
        .where(
            Event.project_id.in_(project_ids),
            Event.branch_id.in_(plan_branch_ids),
        )
        .group_by(Event.project_id)
    )
    for (
        project_id,
        event_count,
        active_event_count,
        implemented_event_count,
        review_pending_event_count,
        archived_event_count,
    ) in event_rows.all():
        summary = summaries[project_id]
        summary.event_count = int(event_count or 0)
        summary.active_event_count = int(active_event_count or 0)
        summary.implemented_event_count = int(implemented_event_count or 0)
        summary.review_pending_event_count = int(review_pending_event_count or 0)
        summary.archived_event_count = int(archived_event_count or 0)

    variable_rows = await session.execute(
        select(Variable.project_id, func.count(Variable.id))
        .where(
            Variable.project_id.in_(project_ids),
            Variable.branch_id.in_(plan_branch_ids),
        )
        .group_by(Variable.project_id)
    )
    for project_id, variable_count in variable_rows.all():
        summaries[project_id].variable_count = int(variable_count or 0)

    scan_rows = await session.execute(
        select(ScanConfig.project_id, func.count(ScanConfig.id))
        .where(ScanConfig.project_id.in_(project_ids))
        .group_by(ScanConfig.project_id)
    )
    for project_id, scan_count in scan_rows.all():
        summaries[project_id].scan_count = int(scan_count or 0)

    metric_rows = await session.execute(
        select(MetricDefinition.project_id, func.count(MetricDefinition.id))
        .where(MetricDefinition.project_id.in_(project_ids))
        .group_by(MetricDefinition.project_id)
    )
    for project_id, metric_count in metric_rows.all():
        summaries[project_id].metric_count = int(metric_count or 0)

    # Destinations AND their enabled rules in one pass. A destination with no
    # enabled rule routes nothing, so callers that ask "is alerting wired up?"
    # (the onboarding checklist) need both numbers. The LEFT
    # JOIN keeps rule-less destinations in the destination count, and
    # COUNT(DISTINCT ...) stops the join fan-out inflating it; the CASE yields
    # NULL for disabled rows, which COUNT skips.
    alert_rows = await session.execute(
        select(
            AlertDestination.project_id,
            func.count(func.distinct(AlertDestination.id)),
            func.count(func.distinct(case((AlertRule.enabled.is_(True), AlertRule.id)))),
        )
        .select_from(AlertDestination)
        .outerjoin(AlertRule, AlertRule.destination_id == AlertDestination.id)
        .where(AlertDestination.project_id.in_(project_ids))
        .group_by(AlertDestination.project_id)
    )
    for project_id, alert_destination_count, alert_rule_count in alert_rows.all():
        summary = summaries[project_id]
        summary.alert_destination_count = int(alert_destination_count or 0)
        summary.alert_rule_count = int(alert_rule_count or 0)

    await _populate_latest_scan_jobs(session, summaries)
    await _populate_failing_scan_configs(session, summaries)
    await _populate_monitoring_signals(session, summaries)
    await _populate_open_property_drifts(session, summaries)
    await _populate_firing_monitor_counts(session, summaries)
    await _populate_open_incident_counts(session, summaries)
    await _populate_failing_alert_destinations(session, summaries)

    return summaries


async def _populate_open_property_drifts(
    session: AsyncSession,
    summaries: dict[uuid.UUID, ProjectSummary],
) -> None:
    """Stamp each summary with open property drift counts from ``open_signals``."""
    if not summaries:
        return
    counts = await open_property_drift_counts(session, list(summaries))
    for project_id, count in counts.items():
        summaries[project_id].open_property_drift_count = count


async def _populate_failing_alert_destinations(
    session: AsyncSession,
    summaries: dict[uuid.UUID, ProjectSummary],
) -> None:
    """Count enabled alert destinations per project whose latest delivery failed.

    Per-destination so a newer success on another destination does not mask a
    broken channel, and disabled destinations are excluded.
    """
    if not summaries:
        return

    # One correlated LIMIT-1 lookup per enabled destination, which walks
    # ``ix_alert_delivery_destination_created`` backwards and stops at the first
    # row. Do not rank with ``row_number()``: that reads the whole unbounded
    # delivery history on every summary read.
    latest_status = (
        select(AlertDelivery.status)
        .where(AlertDelivery.destination_id == AlertDestination.id)
        .order_by(AlertDelivery.created_at.desc(), AlertDelivery.id.desc())
        .limit(1)
        .correlate(AlertDestination)
        .scalar_subquery()
    )
    rows = await session.execute(
        select(AlertDestination.project_id, func.count())
        .where(
            AlertDestination.project_id.in_(list(summaries)),
            AlertDestination.enabled.is_(True),
            latest_status == AlertDeliveryStatus.failed.value,
        )
        .group_by(AlertDestination.project_id)
    )
    for project_id, failing_count in rows.all():
        summaries[project_id].failing_alert_destination_count = int(failing_count or 0)


async def _populate_open_incident_counts(
    session: AsyncSession,
    summaries: dict[uuid.UUID, ProjectSummary],
) -> None:
    """Stamp each summary with open alert-inbox incident counts.

    Delegates to ``alerting_deliveries.count_open_incidents`` so sidebar badges
    stay in sync with ``list_alert_inbox`` windows, caps, and lapsed mutes.
    """
    if not summaries:
        return

    counts = await alerting_deliveries.count_open_incidents(session, list(summaries))
    for project_id, count in counts.items():
        summaries[project_id].open_incident_count = count


async def _populate_failing_scan_configs(
    session: AsyncSession,
    summaries: dict[uuid.UUID, ProjectSummary],
) -> None:
    """Count scan configs per project whose most recent job failed.

    Partitions by ``scan_config_id`` (not ``project_id``) so a newer success on
    another config does not hide a continuously failing scan config.
    """
    if not summaries:
        return

    ranked_jobs = (
        select(
            ScanConfig.project_id.label("project_id"),
            ScanJob.status.label("status"),
            func.row_number()
            .over(
                partition_by=ScanJob.scan_config_id,
                order_by=(ScanJob.created_at.desc(), ScanJob.id.desc()),
            )
            .label("row_number"),
        )
        .join(ScanConfig, ScanConfig.id == ScanJob.scan_config_id)
        .where(ScanConfig.project_id.in_(list(summaries)))
        .subquery()
    )

    rows = await session.execute(
        select(ranked_jobs.c.project_id, func.count())
        .where(
            ranked_jobs.c.row_number == 1,
            ranked_jobs.c.status == ScanJobStatus.failed.value,
        )
        .group_by(ranked_jobs.c.project_id)
    )
    for project_id, failing_count in rows.all():
        summaries[project_id].failing_scan_config_count = int(failing_count or 0)


async def _populate_firing_monitor_counts(
    session: AsyncSession,
    summaries: dict[uuid.UUID, ProjectSummary],
) -> None:
    """Count firing alert rules per project via ``summarize_monitor_states``.

    Must stay in sync with ``alerting_monitors.get_monitors_summary`` so
    project summaries match ``MonitorsSummaryResponse.firing_count``.
    """
    if not summaries:
        return

    rule_rows = (
        await session.execute(
            select(AlertDestination.project_id, AlertRule.id)
            .join(AlertDestination, AlertDestination.id == AlertRule.destination_id)
            .where(AlertDestination.project_id.in_(list(summaries)))
        )
    ).all()
    if not rule_rows:
        return

    rule_ids = [rule_id for _project_id, rule_id in rule_rows]
    states_by_rule: dict[uuid.UUID, list[AlertRuleState]] = defaultdict(list)
    states = (
        (await session.execute(select(AlertRuleState).where(AlertRuleState.rule_id.in_(rule_ids))))
        .scalars()
        .all()
    )
    for state in states:
        states_by_rule[state.rule_id].append(state)

    # Same per-grid horizon as the Monitors screen and dispatch.
    interval_of = await load_monitor_state_intervals(session, states)
    now = datetime.now(UTC)
    for project_id, rule_id in rule_rows:
        rollup = summarize_monitor_states(
            states_by_rule.get(rule_id, []), now=now, interval_of=interval_of
        )
        if rollup.status == "firing":
            summaries[project_id].firing_monitor_count += 1


async def _populate_latest_scan_jobs(
    session: AsyncSession,
    summaries: dict[uuid.UUID, ProjectSummary],
) -> None:
    if not summaries:
        return

    ranked_jobs = (
        select(
            ScanConfig.project_id.label("project_id"),
            ScanJob.id.label("job_id"),
            ScanJob.scan_config_id.label("scan_config_id"),
            ScanConfig.name.label("scan_name"),
            ScanJob.status.label("status"),
            ScanJob.started_at.label("started_at"),
            ScanJob.completed_at.label("completed_at"),
            ScanJob.result_summary.label("result_summary"),
            ScanJob.error_message.label("error_message"),
            ScanJob.created_at.label("created_at"),
            func.row_number()
            .over(
                partition_by=ScanConfig.project_id,
                order_by=(ScanJob.created_at.desc(), ScanJob.id.desc()),
            )
            .label("row_number"),
        )
        .join(ScanConfig, ScanConfig.id == ScanJob.scan_config_id)
        .where(ScanConfig.project_id.in_(list(summaries)))
        .subquery()
    )

    rows = await session.execute(
        select(
            ranked_jobs.c.project_id,
            ranked_jobs.c.job_id,
            ranked_jobs.c.scan_config_id,
            ranked_jobs.c.scan_name,
            ranked_jobs.c.status,
            ranked_jobs.c.started_at,
            ranked_jobs.c.completed_at,
            ranked_jobs.c.result_summary,
            ranked_jobs.c.error_message,
            ranked_jobs.c.created_at,
        ).where(ranked_jobs.c.row_number == 1)
    )
    for row in rows.all():
        summaries[row.project_id].latest_scan_job = ProjectLatestScanJob(
            id=row.job_id,
            scan_config_id=row.scan_config_id,
            scan_name=row.scan_name,
            status=row.status,
            started_at=row.started_at,
            completed_at=row.completed_at,
            result_summary=row.result_summary,
            error_message=row.error_message,
            created_at=row.created_at,
        )


async def _load_scope_names(
    session: AsyncSession,
    anomalies: list[MetricAnomaly],
) -> tuple[dict[uuid.UUID, str], dict[uuid.UUID, str]]:
    event_ids = {anomaly.event_id for anomaly in anomalies if anomaly.event_id is not None}
    event_type_ids = {
        anomaly.event_type_id for anomaly in anomalies if anomaly.event_type_id is not None
    }

    event_names: dict[uuid.UUID, str] = {}
    if event_ids:
        event_rows = await session.execute(
            select(Event.id, Event.name).where(Event.id.in_(event_ids))
        )
        event_names = {event_id: name for event_id, name in event_rows.all()}

    event_type_names: dict[uuid.UUID, str] = {}
    if event_type_ids:
        event_type_rows = await session.execute(
            select(EventType.id, EventType.display_name).where(EventType.id.in_(event_type_ids))
        )
        event_type_names = {
            event_type_id: display_name for event_type_id, display_name in event_type_rows.all()
        }

    return event_names, event_type_names


def _resolve_scope_name(
    anomaly: MetricAnomaly,
    *,
    event_names: dict[uuid.UUID, str],
    event_type_names: dict[uuid.UUID, str],
) -> str:
    if anomaly.scope_type == SCOPE_PROJECT_TOTAL:
        return PROJECT_TOTAL_NAME
    if anomaly.event_type_id is not None:
        return event_type_names.get(anomaly.event_type_id, "Event type")
    if anomaly.event_id is not None:
        return event_names.get(anomaly.event_id, "Event")
    return anomaly.scope_ref


async def _populate_monitoring_signals(
    session: AsyncSession,
    summaries: dict[uuid.UUID, ProjectSummary],
) -> None:
    if not summaries:
        return

    project_ids = list(summaries)

    # Catalog-metric signals have no scan config, so count them via their own
    # loader (never as ``latest_signal``). Both halves drop hidden or triaged
    # signals so the badge matches the Anomalies page "Needs verdict" view.
    metric_keys: dict[uuid.UUID, list[signal_triage_service.SignalKey]] = {}
    for signal in await open_metric_signals(session, project_ids):
        anomaly = signal.anomaly
        if is_significant_signal(
            anomaly.actual_count, anomaly.expected_count, count_shaped=signal.count_shaped
        ):
            metric_keys.setdefault(signal.project_id, []).append(signal_key(anomaly))
    metric_hidden = await signal_triage_service.uncounted_signal_keys(session, metric_keys)
    for project_id, keys in metric_keys.items():
        hidden = metric_hidden.get(project_id, set())
        summaries[project_id].monitoring_signal_count += sum(key not in hidden for key in keys)

    # Scan-backed open signals share ``open_signals.open_counted_scan_signals``
    # with the health score: significant (relative effect >= 0.5) including
    # incident children (no dedup, matching AnomaliesPage open counts) and
    # triage-filtered, ordered newest bucket first per project.
    open_rows = await open_counted_scan_signals(session, project_ids, SCAN_SCOPES)
    if not open_rows:
        return

    event_names, event_type_names = await _load_scope_names(
        session, [row.anomaly for row in open_rows]
    )
    for row in open_rows:
        anomaly = row.anomaly
        summary = summaries[row.project_id]
        summary.monitoring_signal_count += 1

        latest = ProjectLatestSignal(
            scan_config_id=anomaly.scan_config_id,
            scan_name=row.scan_name,
            scope_type=anomaly.scope_type,
            scope_ref=anomaly.scope_ref,
            scope_name=_resolve_scope_name(
                anomaly,
                event_names=event_names,
                event_type_names=event_type_names,
            ),
            state=row.state,
            bucket=anomaly.bucket,
            actual_count=anomaly.actual_count,
            expected_count=anomaly.expected_count,
            z_score=anomaly.z_score,
            direction=anomaly.direction,
        )
        if summary.latest_signal is None or latest.bucket > summary.latest_signal.bucket:
            summary.latest_signal = latest


async def _serialize_project(
    session: AsyncSession, project: Project, *, branch_id: uuid.UUID | None = None
) -> ProjectResponse:
    summary = (await _get_project_summaries(session, [project.id], branch_id=branch_id))[project.id]
    response = ProjectResponse.model_validate(project)
    response.summary = summary
    response.generation_progress = await _demo_generation_progress(session, project)
    if project.is_demo:
        response.demo_history_progress = await demo_status.fill_progress(session, project)
    return response


async def _demo_generation_progress(session: AsyncSession, project: Project) -> int | None:
    """How far a seeding demo's history replay is, 0-100; None outside that stage.

    Read off the replay jobs' own progress summaries, which the replay commits
    after every chunk, so a poll sees it move while the seed task runs.
    """
    if (
        not project.is_demo
        or project.generation_status != ProjectGenerationStatus.seeding.value
        or project.generation_stage != demo_status.STAGE_HISTORY
    ):
        return None
    config_id = await demo_status.demo_scan_config_id(session, project.id)
    if config_id is None:
        return 0
    summaries = await demo_status.replay_summaries(session, config_id)
    return demo_status.history_progress(summaries, span=demo_status.first_build_span())


def _serialize_projects(
    projects: list[Project], summaries: dict[uuid.UUID, ProjectSummary]
) -> list[ProjectResponse]:
    return [
        ProjectResponse.model_validate(project).model_copy(
            update={"summary": summaries[project.id]}
        )
        for project in projects
    ]


async def list_projects(session: AsyncSession, user: User) -> list[ProjectResponse]:
    """Return listable projects in the bound organization that ``user`` may see.

    Caches per organization and applies per-user membership filtering after the
    cache read so membership changes need no cache invalidation.
    """
    organization_id = require_org_id()
    visible = await member_project_ids(session, user, organization_id)
    return _only_visible(await _list_org_projects(session, organization_id), visible)


def _only_visible(
    responses: list[ProjectResponse], visible: set[uuid.UUID] | None
) -> list[ProjectResponse]:
    if visible is None:
        return responses
    return [response for response in responses if response.id in visible]


async def _list_org_projects(
    session: AsyncSession, organization_id: uuid.UUID
) -> list[ProjectResponse]:
    # Keyed and filtered by organization so tenants never share cache entries.
    list_key = cache.key_projects_list(organization_id)
    cached = await cache.get_json(list_key)
    if cached is not None:
        return [ProjectResponse.model_validate(item) for item in cached]

    # Hide demos that are still seeding or failed: a partially built or failed
    # demo must never surface as a real workspace. Real projects (is_demo=False)
    # and successfully seeded demos (generation_status="ready") are listed.
    result = await session.execute(
        select(Project)
        .where(
            Project.organization_id == organization_id,
            or_(
                Project.is_demo.is_(False),
                Project.generation_status == ProjectGenerationStatus.ready.value,
            ),
        )
        .order_by(Project.created_at.desc())
    )
    projects = list(result.scalars().all())
    summaries = await _get_project_summaries(session, [project.id for project in projects])
    responses = _serialize_projects(projects, summaries)
    await cache.set_json(
        list_key,
        [response.model_dump(mode="json") for response in responses],
        ttl_seconds=await _projects_list_ttl(session, [project.id for project in projects]),
    )
    return responses


_PROJECTS_LIST_TTL_SECONDS = 60


async def _projects_list_ttl(session: AsyncSession, project_ids: list[uuid.UUID]) -> int:
    """Return project-list cache TTL, capped by the earliest timed mute expiry.

    ``monitoring_signal_count`` excludes muted signals and nothing invalidates
    this cache when a mute lapses, so the cache must expire when the mute ends.
    """
    now = datetime.now(UTC)
    expiry = await signal_triage_service.earliest_mute_expiry(session, project_ids, now=now)
    if expiry is None:
        return _PROJECTS_LIST_TTL_SECONDS
    remaining = math.ceil((expiry - now).total_seconds())
    return max(1, min(_PROJECTS_LIST_TTL_SECONDS, remaining))


async def with_can_mutate(
    session: AsyncSession,
    projects: Sequence[ProjectResponse],
    user: User,
    may_mutate: Callable[[Sequence[ProjectMutationScope]], Awaitable[Mapping[uuid.UUID, bool]]],
) -> list[ProjectResponse]:
    """Return copies of ``projects`` annotated with ``can_mutate`` and ``my_role``.

    Uses one batch :func:`member_roles` query and one batch ``may_mutate`` call
    (``api.deps.can_mutate_projects``). Always run after ``list_projects`` cache
    reads because both fields are user-specific.
    """
    roles = await member_roles(session, user, [project.id for project in projects])
    scopes = [
        ProjectMutationScope(
            project_id=project.id, is_demo=project.is_demo, role=roles.get(project.id)
        )
        for project in projects
    ]
    allowed = await may_mutate(scopes)
    annotated: list[ProjectResponse] = []
    for project in projects:
        role = roles.get(project.id)
        update: dict[str, object] = {"can_mutate": allowed.get(project.id, False)}
        if role is not None:
            update["my_role"] = role
        annotated.append(project.model_copy(update=update))
    return annotated


# A demo's ``demo_last_accessed_at`` is only rewritten when it is this stale, so a
# burst of reads doesn't turn every GET into a write. Comfortably tighter than the
# tick's idle-pause window so an active viewer always keeps the demo resumed.
_DEMO_ACCESS_TOUCH_SECONDS = 60


async def get_project(
    session: AsyncSession, slug: str, *, branch_id: uuid.UUID | None = None
) -> ProjectResponse:
    """The project with its summary; ``branch_id`` scopes the plan counters."""
    project = await resolve_project(session, slug)
    # Decide WHILE attributes are fresh, serialize, then commit the touch last: the
    # commit expires the ORM object, but the response is already a detached model,
    # so serialization never lazy-loads on the async session (MissingGreenlet).
    should_touch = _should_touch_demo_access(project)
    response = await _serialize_project(session, project, branch_id=branch_id)
    if should_touch:
        project.demo_last_accessed_at = datetime.now(UTC)
        await session.commit()
    return response


def _should_touch_demo_access(project: Project) -> bool:
    """Return whether to bump a ready demo's ``demo_last_accessed_at`` timestamp.

    Keeps active demos running (the worker pauses demos idle past
    ``DEMO_IDLE_PAUSE_MINUTES``). Throttled by ``_DEMO_ACCESS_TOUCH_SECONDS``
    so repeated GETs do not write on every request; no-op for non-ready or real projects.
    """
    if not project.is_demo:
        return False
    # A shell still seeding on the worker is polled, not used, and its row
    # belongs to the seed's transaction until it is promoted.
    if project.generation_status != ProjectGenerationStatus.ready.value:
        return False
    last = project.demo_last_accessed_at
    if last is None:
        return True
    return (datetime.now(UTC) - last).total_seconds() >= _DEMO_ACCESS_TOUCH_SECONDS


async def create_project(
    session: AsyncSession,
    data: ProjectCreate,
    *,
    created_by: uuid.UUID | None = None,
) -> ProjectCreateResponse:
    """Create a real project in the bound org, optionally seeding a template branch.

    Resolves ``data.template_id`` before writing (422 if unknown) and seeds the
    draft branch in one transaction so failures roll back everything while
    ``main`` stays empty. ``created_by`` is optional for scripts.
    """
    template = (
        project_template_service.resolve_template(data.template_id)
        if data.template_id is not None
        else None
    )
    # Require a bound organization (fail closed); slugs are unique per org. The 409,
    # here and on rename, does tell a non-member that the slug exists in this org.
    organization_id = require_org_id()
    if await project_slug_taken(session, organization_id, data.slug):
        raise HTTPException(status_code=409, detail="Project with this slug already exists")

    project = Project(
        **data.model_dump(exclude={"template_id"}),
        created_by_user_id=created_by,
        organization_id=organization_id,
    )
    session.add(project)
    await session.flush()
    # Every project owns one main branch (the live plan); create it up front so
    # branch_id resolution on plan entities is a plain read thereafter.
    main_branch_id = await plan_branch_lookup.ensure_main_branch_id(session, project.id)
    # Volume detection is on for a new project; same transaction as the project.
    # A demo does not come through here: its builder writes its own row.
    project_anomaly_settings_service.enable_for_new_project(session, project.id)
    # The creator is an editor member from the first commit: without the row a
    # non-owner creator could not even see the project they just made.
    if created_by is not None:
        await grant_membership(
            session,
            project_id=project.id,
            user_id=created_by,
            added_by_user_id=created_by,
        )
    template_branch_id: uuid.UUID | None = None
    if template is not None:
        branch = await project_template_service.apply_template(
            session,
            project_id=project.id,
            slug=project.slug,
            main_branch_id=main_branch_id,
            template=template,
            created_by=created_by,
        )
        template_branch_id = branch.id
    await session.commit()
    await session.refresh(project)
    await cache.delete_prefix(cache.prefix_projects())
    serialized = await _serialize_project(session, project)
    return ProjectCreateResponse(**serialized.model_dump(), template_branch_id=template_branch_id)


async def update_project(session: AsyncSession, slug: str, data: ProjectUpdate) -> ProjectResponse:
    project = await resolve_project(session, slug)
    update_data = data.model_dump(exclude_unset=True)
    new_slug = update_data.get("slug")
    if new_slug is not None and new_slug != project.slug:
        # A change only: a project keeps a legacy slug that is now reserved, and
        # the settings form resends it unchanged with every save.
        try:
            reject_reserved_slug(new_slug)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if (
        new_slug is not None
        and new_slug != project.slug
        and await project_slug_taken(
            session, project.organization_id, new_slug, exclude_project_id=project.id
        )
    ):
        raise HTTPException(status_code=409, detail="Project with this slug already exists")
    for key, value in update_data.items():
        setattr(project, key, value)
    slug_changed = new_slug is not None and new_slug != slug
    await session.commit()
    await session.refresh(project)
    await cache.delete_prefix(cache.prefix_projects())
    if slug_changed:
        await _invalidate_project_caches(project.id)
        branch_ids = (
            await session.scalars(select(PlanBranch.id).where(PlanBranch.project_id == project.id))
        ).all()
        for branch_id in branch_ids:
            await search_service.reindex_project_branch(
                session, project_id=project.id, branch_id=branch_id, slug=project.slug
            )
    return await _serialize_project(session, project)


def demo_data_source_name(slug: str) -> str:
    """Return the canonical DataSource name used by the demo project for *slug*."""
    return f"Demo warehouse {slug}"


async def purge_project_rows(session: AsyncSession, project: Project) -> None:
    """Delete a project, its owned data sources, and metric anomalies without committing.

    Explicitly deletes ``scope_type='metric'`` ``MetricAnomaly`` rows (no FK,
    would otherwise orphan on cascade). Flushes so same-transaction re-creates
    under the same slug (demo reset) do not hit the unique constraint.
    """
    metric_ids = (
        await session.scalars(
            select(MetricDefinition.id).where(MetricDefinition.project_id == project.id)
        )
    ).all()
    if metric_ids:
        await session.execute(
            delete(MetricAnomaly).where(
                MetricAnomaly.scope_type == MetricScopeType.metric.value,
                MetricAnomaly.scope_ref.in_([str(metric_id) for metric_id in metric_ids]),
            )
        )
    await session.execute(delete(DataSource).where(DataSource.project_id == project.id))
    await session.delete(project)
    await session.flush()


async def delete_project(session: AsyncSession, slug: str) -> None:
    project = await resolve_project(session, slug)
    project_id = project.id
    await purge_project_rows(session, project)
    await session.commit()
    await cache.delete_prefix(cache.prefix_projects())
    await cache.delete_prefix(cache.prefix_data_sources())
    await _invalidate_project_caches(project_id)
    await _forget_purged_project(project_id)


async def forget_purged_project(project_id: uuid.UUID) -> None:
    """Every id-keyed cache and realtime key of a purged project (org deletion)."""
    await _invalidate_project_caches(project_id)
    await _forget_purged_project(project_id)


async def _forget_purged_project(project_id: uuid.UUID) -> None:
    """Drop id-keyed state that only a purged project's id can reach.

    Not part of :func:`_invalidate_project_caches`, which also runs on a slug
    rename: the stream's sequence and replay ring must survive that.
    """
    await cache.delete_prefix(cache.prefix_health(project_id))
    await realtime.async_drop_project_keys(project_id)


async def _invalidate_project_caches(project_id: uuid.UUID) -> None:
    """Drop the project's event-type, meta-field and signal caches (keyed by id)."""
    await cache.delete_prefix(cache.prefix_event_types(project_id))
    await cache.delete_prefix(cache.prefix_meta_fields(project_id))
    await cache.delete_prefix(cache.prefix_signals(project_id))
