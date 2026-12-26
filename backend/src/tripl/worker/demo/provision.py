"""Phase 2 of demo provisioning: seed a committed shell on the worker.

``demo_service.create_demo_project`` commits a hidden ``seeding`` shell and
enqueues ``SEED_DEMO_PROJECT``; :func:`finish_demo_provision` runs on the
worker, authors the plan (:mod:`tripl.worker.demo.scenario`), runs the scan,
metrics replay and signal stages (:mod:`tripl.worker.demo.pipeline`), and
promotes the shell to ``ready`` (or purges it on a cancel or failure).
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import cache
from tripl.context import OrgRef, bound_org, current_request_id
from tripl.models.audit_log import AuditLog
from tripl.models.domain_enums import DemoHistoryStatus, ProjectGenerationStatus
from tripl.models.organization import Organization
from tripl.models.project import Project
from tripl.models.user import User
from tripl.services.accounts import invitation_service
from tripl.services.audit import audit_service
from tripl.services.demo import demo_service, demo_status
from tripl.services.plan import plan_branch_lookup
from tripl.services.projects import project_service
from tripl.worker.demo import history, pipeline
from tripl.worker.demo.context import DEMO_SEED, DemoContext
from tripl.worker.demo.scenario import finish_authored_content, seed_authored_plan

logger = logging.getLogger(__name__)

DEMO_PROVISION_CANCELLED_EVENT = "demo.provision.cancelled"
DEMO_PROVISION_RESTARTED_EVENT = "demo.provision.restarted"


def _demo_clock() -> datetime:
    """The demo's seed instant, floored to the hour so series land on buckets."""
    return datetime.now(tz=UTC).replace(minute=0, second=0, microsecond=0)


async def finish_demo_provision(session: AsyncSession, project_id: uuid.UUID) -> str:
    """Phase 2: seed the shell in stages and promote it to ``ready``.

    Runs on the worker. Returns what became of the shell: ``ready``,
    ``failed``, ``cancelled``, or ``skipped`` when there is no seeding shell
    to finish — a re-claimed job, or a shell a cancel already removed.

    The stages (``plan``, ``scan``, ``history``, ``signals``) each commit, as
    the worker's own scan and collection do, so the UI can show the phase and
    the replay's progress. A cancel is honoured between stages and a failure at
    any point purges what was seeded: neither leaves a partial demo behind.
    """
    shell = await session.get(Project, project_id)
    if shell is None or shell.generation_status != ProjectGenerationStatus.seeding.value:
        return "skipped"
    if shell.generation_stage not in (
        None,
        demo_service._INIT_STAGE,
        demo_service.DEMO_CANCEL_REQUESTED_STAGE,
    ):
        # A re-claimed seed: the worker died mid-build and lost its lease, so
        # the job was claimed again. Re-authoring the plan over what the first
        # attempt committed would collide, so that is purged and the build
        # starts over on the same shell.
        logger.info(
            "%s project_id=%s stage=%s",
            DEMO_PROVISION_RESTARTED_EVENT,
            project_id,
            shell.generation_stage,
        )
        await _replace_shell(session, project_id, ProjectGenerationStatus.seeding, None)
        shell = await session.get(Project, project_id)
        if shell is None:
            return "skipped"
    slug = shell.slug
    created_by = shell.created_by_user_id
    organization_id = shell.organization_id
    name = shell.name
    branch_id = await plan_branch_lookup.ensure_main_branch_id(session, project_id)
    now = _demo_clock()
    org_slug = await session.scalar(
        select(Organization.slug).where(Organization.id == organization_id)
    )
    # The worker has no request, so nothing bound the demo's organization. Bind
    # it the way the auth dependency would, for any lookup the seed makes.
    with bound_org(OrgRef(id=organization_id, slug=org_slug or "")):
        return await _seed_and_promote(
            session,
            project_id=project_id,
            branch_id=branch_id,
            slug=slug,
            name=name,
            now=now,
            created_by=created_by,
        )


class _CancelRequested(Exception):
    """The shell was flagged ``cancel_requested`` between two stages."""


async def _enter_stage(session: AsyncSession, project_id: uuid.UUID, stage: str) -> None:
    """Record the stage the seed is entering, unless a cancel got there first.

    A conditional UPDATE, so the seed can never overwrite the cancel flag a
    second request just committed; finding it raises :class:`_CancelRequested`.
    """
    result = await session.execute(
        update(Project)
        .where(
            Project.id == project_id,
            or_(
                Project.generation_stage.is_(None),
                Project.generation_stage != demo_service.DEMO_CANCEL_REQUESTED_STAGE,
            ),
        )
        .values(generation_stage=stage)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    if getattr(result, "rowcount", 0) != 1:
        raise _CancelRequested


async def _raise_if_cancelled(session: AsyncSession, project_id: uuid.UUID) -> None:
    if await _cancel_requested(session, project_id):
        raise _CancelRequested


async def _cancel_requested(session: AsyncSession, project_id: uuid.UUID) -> bool:
    """Re-read the shell's stage from the database, bypassing the identity map.

    A column-only SELECT always emits SQL, so this sees the cancel committed by
    the other request; ``session.get`` could hand back a cached instance loaded
    before it.
    """
    stage = await session.scalar(select(Project.generation_stage).where(Project.id == project_id))
    return stage == demo_service.DEMO_CANCEL_REQUESTED_STAGE


async def _seed_and_promote(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    slug: str,
    name: str,
    now: datetime,
    created_by: uuid.UUID | None,
) -> str:
    deliveries: list[str] = []
    ctx: DemoContext | None = None
    try:
        await _enter_stage(session, project_id, demo_status.STAGE_PLAN)
        ctx = await _seed_demo_content(
            session,
            project_id=project_id,
            branch_id=branch_id,
            slug=slug,
            now=now,
            created_by=created_by,
        )
        await session.commit()
        # ``_seed_demo_content`` is a published test seam (Enterprise's suite
        # replaces it with a no-op to exercise grants and promotion alone,
        # ``test_extension_api_surface``). With no authored plan there is no
        # source to scan and nothing to observe, so the observed stages are
        # skipped and only the promotion below runs.
        if ctx is not None:
            await _enter_stage(session, project_id, demo_status.STAGE_SCAN)
            await pipeline.run_scan_stage(session, ctx)
            await _enter_stage(session, project_id, demo_status.STAGE_HISTORY)
            await pipeline.run_history_stage(
                session,
                ctx,
                deliveries=deliveries,
                between_jobs=lambda: _raise_if_cancelled(session, project_id),
            )
            await _enter_stage(session, project_id, demo_status.STAGE_SIGNALS)
            await pipeline.run_signals_stage(session, ctx)
            # Branches and the audit trail see main as the pipeline left it
            # (``finish_authored_content``): a branch snapshotted before the scan
            # would open behind main.
            await finish_authored_content(session, ctx)
            await session.commit()
        await _raise_if_cancelled(session, project_id)
    except _CancelRequested:
        await _discard_seed(session, project_id)
        logger.info("%s slug=%s", DEMO_PROVISION_CANCELLED_EVENT, slug)
        return "cancelled"
    except Exception as exc:
        # Diagnosable failure: a stable event name plus the full traceback and
        # the failing DB statement/constraint. The client sees only the
        # ``failed`` status and a generic message.
        logger.warning(
            "%s slug=%s request_id=%s error=%s detail=%s",
            demo_service.DEMO_PROVISION_FAILED_EVENT,
            slug,
            current_request_id() or "-",
            type(exc).__name__,
            demo_service._db_failure_detail(exc),
            exc_info=exc,
        )
        await session.rollback()
        await _replace_with_failed_shell(session, project_id, _safe_generation_error(exc))
        return "failed"

    # The first build replayed the last two days; the rest of the history is
    # filled once the demo is open (``worker.demo.history``).
    fill = ctx is not None and history.needs_fill(now)
    history_values: dict[str, str] = {}
    if ctx is not None:
        history_values["demo_history_status"] = (
            DemoHistoryStatus.filling.value if fill else DemoHistoryStatus.complete.value
        )
    # Conditional, so a cancel committed after the last check still wins. The
    # row stays locked until the commit below, so a later one finds it ready.
    result = await session.execute(
        update(Project)
        .where(
            Project.id == project_id,
            or_(
                Project.generation_stage.is_(None),
                Project.generation_stage != demo_service.DEMO_CANCEL_REQUESTED_STAGE,
            ),
        )
        .values(
            generation_status=ProjectGenerationStatus.ready.value,
            generation_stage=None,
            generation_error=None,
            demo_seeded_at=now,
            # The recipe this worker seeded, not the one the shell was stamped
            # with: in a mixed-image rolling deploy a web of one build can
            # create the shell and a worker of another seed it.
            demo_recipe_version=demo_status.DEMO_RECIPE_VERSION,
            **history_values,
        )
        .execution_options(synchronize_session=False)
    )
    ready = (
        await session.get(Project, project_id, populate_existing=True)
        if getattr(result, "rowcount", 0) == 1
        else None
    )
    if ready is None:
        await _discard_seed(session, project_id)
        logger.info("%s slug=%s", DEMO_PROVISION_CANCELLED_EVENT, slug)
        return "cancelled"
    # Colleagues invited into this organization (public demo) see it too.
    await invitation_service.share_demo_with_colleagues(session, ready)
    # A demo is a project, and generating one is a person's decision — so it
    # files the same action a hand-made project does. The recipe's own
    # backfilled rows are the ones marked ``demo_seed``; this one is not. A
    # reset filed its own ``project.reset`` instead.
    if not await _was_reset(session, project_id):
        creator = await session.get(User, created_by) if created_by is not None else None
        await audit_service.record(
            session,
            user=creator,
            action="project.create",
            target_type="project",
            target_id=project_id,
            target_name=name,
            project=ready,
            payload={"slug": slug, "name": name, "is_demo": True},
            commit=False,
        )
    await pipeline.enqueue_alert_deliveries(session, deliveries)
    await session.commit()
    await cache.delete_prefix(cache.prefix_projects())
    await cache.delete_prefix(cache.prefix_data_sources())
    if fill:
        await _start_history_fill(session, project_id)
    return "ready"


async def _start_history_fill(session: AsyncSession, project_id: uuid.UUID) -> None:
    """Queue the history fill; a failed enqueue leaves the demo as built."""
    try:
        await history.enqueue_demo_history_fill(session, project_id, current_request_id())
    except Exception:
        logger.warning(
            "%s project_id=%s error=enqueue_failed",
            demo_status.DEMO_HISTORY_FILL_FAILED_EVENT,
            project_id,
            exc_info=True,
        )
        await history.set_fill_status(session, project_id, DemoHistoryStatus.failed)


async def _was_reset(session: AsyncSession, project_id: uuid.UUID) -> bool:
    found = await session.scalar(
        select(AuditLog.id)
        .where(AuditLog.project_id == project_id, AuditLog.action == "project.reset")
        .limit(1)
    )
    return found is not None


async def _discard_seed(session: AsyncSession, project_id: uuid.UUID) -> None:
    """A cancelled demo never existed: drop the shell, its content and its trail."""
    await session.rollback()
    cancelled = await session.get(Project, project_id)
    if cancelled is not None:
        await demo_service._purge_audit_trail(session, cancelled)
        await project_service.purge_project_rows(session, cancelled)
        await session.commit()
    await cache.delete_prefix(cache.prefix_projects())
    await cache.delete_prefix(cache.prefix_data_sources())


async def _replace_with_failed_shell(
    session: AsyncSession, project_id: uuid.UUID, error: str
) -> None:
    """Purge what a failed seed committed and leave the bare ``failed`` marker.

    The stages commit as they go, so a failure cannot simply roll back. The
    replacement keeps the shell's id, slug, name and creator (with their
    membership, so they can still read the failure) and nothing else; the
    sweep reclaims it after :data:`tripl.services.demo.demo_service.FAILED_SHELL_RETENTION_DAYS`.
    """
    await _replace_shell(session, project_id, ProjectGenerationStatus.failed, error)


async def _replace_shell(
    session: AsyncSession,
    project_id: uuid.UUID,
    status: ProjectGenerationStatus,
    error: str | None,
) -> None:
    """Purge a shell's content; keep its id, slug, name, creator and grants.

    ``failed`` leaves the failure marker; ``seeding`` a fresh shell a re-claimed
    seed builds on again, which keeps the ``project.reset`` row a reset filed so
    the rebuilt demo still files no ``project.create``.
    """
    shell = await session.get(Project, project_id)
    if shell is None:
        return
    keep = ("project.reset",) if status is ProjectGenerationStatus.seeding else ()
    kept = list(
        (
            await session.execute(
                select(AuditLog.id).where(
                    AuditLog.project_id == project_id, AuditLog.action.in_(keep)
                )
            )
        ).scalars()
    )
    replacement = await demo_service._purge_and_recreate(
        session, shell, new_id=project_id, created_by=shell.created_by_user_id, keep=keep
    )
    if status is not ProjectGenerationStatus.seeding:
        replacement.generation_status = status.value
        replacement.generation_stage = None
        replacement.generation_error = error
    if kept:
        await session.execute(
            update(AuditLog)
            .where(AuditLog.id.in_(kept))
            .values(project_id=project_id)
            .execution_options(synchronize_session=False)
        )
    await session.commit()
    await cache.delete_prefix(cache.prefix_projects())
    await cache.delete_prefix(cache.prefix_data_sources())


def _safe_generation_error(exc: Exception) -> str:
    """Short, user-safe failure summary — never internals (SQL, secrets, trace)."""
    return f"Demo provisioning failed during seeding ({type(exc).__name__})."


async def _seed_demo_content(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    slug: str,
    now: datetime,
    created_by: uuid.UUID | None = None,
) -> DemoContext:
    """Build the scenario context and author the plan the scan will read.

    Everything but the branches and the audit trail (``finish_authored_content``),
    which :func:`_seed_and_promote` authors once the observed stages wrote to
    main. Kept as a module-level attribute (not inlined) so provisioning tests
    can monkeypatch it. Does not commit; returns the context the pipeline stages
    continue from.
    """
    ctx = DemoContext(
        project_id=project_id,
        branch_id=branch_id,
        slug=slug,
        now=now,
        seed=DEMO_SEED,
        created_by=created_by,
    )
    await seed_authored_plan(session, ctx)
    return ctx
