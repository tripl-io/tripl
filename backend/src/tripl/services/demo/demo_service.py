"""Demo project generator (request-path shell management).

Creates a hidden ``seeding`` project shell and hands phase 2 — authoring the
plan (:mod:`tripl.worker.demo.scenario`) and running tripl's real scan and
metrics replay over the shared demo warehouse (:mod:`tripl.worker.demo.pipeline`)
— to the worker (:mod:`tripl.worker.demo.provision`). ``DEMO_RECIPE_VERSION`` is
imported from :mod:`tripl.services.demo.demo_status` and exposed in ``__all__`` for
external callers.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Collection
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import cache, extensions
from tripl.context import current_request_id, require_org_id
from tripl.jobs.catalog import SEED_DEMO_PROJECT
from tripl.jobs.queue import enqueue_now
from tripl.models.audit_log import AuditLog
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import ProjectGenerationStatus
from tripl.models.project import Project
from tripl.models.user import User
from tripl.models.worker_queue import JOB_STATUS_QUEUED, JOB_STATUS_RUNNING, WorkerJob
from tripl.schemas.project import DemoCancelResponse, ProjectResponse
from tripl.services.accounts import invitation_service
from tripl.services.audit import audit_service
from tripl.services.demo.demo_status import DEMO_RECIPE_VERSION
from tripl.services.plan import plan_branch_lookup
from tripl.services.projects import project_lookup, project_member_service, project_service

__all__ = [
    "DEMO_RECIPE_VERSION",
    "MAX_DEMOS_PER_CREATOR",
    "create_demo_project",
    "request_demo_cancel",
    "reset_demo_project",
]

logger = logging.getLogger(__name__)

# Stable log event names so demo provisioning/reset failures are greppable and
# alertable in aggregated logs regardless of the underlying exception type.
DEMO_PROVISION_FAILED_EVENT = "demo.provision.failed"
DEMO_RESET_FAILED_EVENT = "demo.reset.failed"
DEMO_SHELL_SWEPT_EVENT = "demo.shell.swept"

# Cancellation handshake. `request_demo_cancel` flags the seeding shell with this
# stage from a second request; the seed task checks for it between its stages
# (``_enter_stage`` never overwrites it) and, finding it, purges what it seeded.
DEMO_CANCEL_REQUESTED_STAGE = "cancel_requested"

# How many live (seeding or ready) demos one creator may hold at once. Demos are
# synthetic workspaces that aggregate into the real workspace roll-ups, so an
# unbounded generator turns an exploratory click into permanent pollution.
# Reset/delete are the intended way to get a fresh one.
MAX_DEMOS_PER_CREATOR = 3

# A `failed` shell is diagnostic residue: hidden from every list, holding its
# slug forever. Keep it long enough to investigate a report, then reclaim it.
FAILED_SHELL_RETENTION_DAYS = 7

# A ``seeding`` shell untouched for this long with no queued or running seed job
# counts as abandoned (its worker died) and is swept. Measured from
# ``updated_at``, which each stage bumps when it starts; a shell whose job is
# still pending or running in ``worker_jobs`` is kept regardless of wait time.
STALLED_SEEDING_HOURS = 1


def _demo_project_name(taken: Collection[str]) -> str:
    """Pick the lowest unused demo name for this creator.

    Reuses the lowest freed number rather than counting live demos, so deleting
    ``Demo Project`` from a pair does not produce a duplicate ``Demo Project 2``.
    """
    if "Demo Project" not in taken:
        return "Demo Project"
    number = 2
    while f"Demo Project {number}" in taken:
        number += 1
    return f"Demo Project {number}"


#: The stage a fresh shell starts in, before the seed enters ``plan``.
_INIT_STAGE = "init"


def _new_demo_project(
    *,
    slug: str,
    created_by: uuid.UUID | None,
    organization_id: uuid.UUID,
    name: str = "Demo Project",
) -> Project:
    """Build a ``seeding`` demo ``Project`` row (shared by create and reset).

    ``organization_id`` is explicit because the column has no default.
    ``demo_recipe_version`` records intended version for pool sizing; the worker
    restamps the actual version on promotion.
    """
    return Project(
        name=name,
        slug=slug,
        description=(
            "A pre-populated demo project. "
            "Explore events, metrics, signals, and distribution drift "
            "without connecting a warehouse."
        ),
        is_demo=True,
        demo_recipe_version=DEMO_RECIPE_VERSION,
        generation_status=ProjectGenerationStatus.seeding.value,
        generation_stage=_INIT_STAGE,
        created_by_user_id=created_by,
        organization_id=organization_id,
    )


async def create_demo_project(
    session: AsyncSession,
    *,
    created_by: uuid.UUID | None = None,
    slug: str | None = None,
) -> ProjectResponse:
    """Commit a hidden ``seeding`` demo shell and enqueue worker provisioning.

    Returns the shell immediately (``generation_status="seeding"``) for client
    polling. Claims a pre-seeded demo from an extension pool if available; else
    enqueues :func:`tripl.worker.demo.provision.finish_demo_provision`.
    """
    explicit_slug = slug is not None
    if slug is None:
        # Unique slug so repeated create calls never collide.
        slug = f"demo-{uuid.uuid4().hex[:6]}"

    # Reclaim long-dead failed shells before minting another one. Failed shells
    # only ever appear on this path, so this is also the only path that needs to
    # sweep them — no extra scheduled job to keep alive.
    await _sweep_failed_demo_shells(session)

    # The organization the demo is created in; nothing is written without one.
    organization_id = require_org_id()
    live_names = await _live_demo_names(session, created_by, organization_id)
    live = len(live_names)
    if created_by is not None and live >= MAX_DEMOS_PER_CREATOR:
        raise HTTPException(
            status_code=409,
            detail=(
                f"You already have {live} demo projects (the limit is "
                f"{MAX_DEMOS_PER_CREATOR}). Reset or delete one before generating another."
            ),
        )

    if created_by is not None and not explicit_slug:
        # A demo an extension seeded ahead of time (the Enterprise demo pool).
        ready = await extensions.claim_ready_demo(
            session,
            visitor_id=created_by,
            organization_id=organization_id,
            name=_demo_project_name(live_names),
        )
        if ready is not None:
            extension, claimed = ready
            # Committed by ``_record_claim`` with the claim's audit restamp.
            await invitation_service.share_demo_with_colleagues(session, claimed)
            await _record_claim(session, claimed, created_by)
            await extension.on_ready_demo_claimed()
            return await project_service.get_project(session, claimed.slug)

    project = _new_demo_project(
        slug=slug,
        created_by=created_by,
        organization_id=organization_id,
        name=_demo_project_name(live_names),
    )
    session.add(project)
    await session.flush()
    project_id = project.id
    await plan_branch_lookup.ensure_main_branch_id(session, project_id)
    # The creator is the demo's one member (a non-member cannot see a project),
    # so they can poll the shell, cancel it, and see a failure marker.
    if created_by is not None:
        await project_member_service.grant_membership(
            session, project_id=project_id, user_id=created_by, added_by_user_id=created_by
        )
    await session.commit()
    await cache.delete_prefix(cache.prefix_projects())

    await _enqueue_seed_or_503(session, project, DEMO_PROVISION_FAILED_EVENT)
    try:
        return await project_service.get_project(session, slug)
    except HTTPException as exc:
        # Only when the seed ran before this read (an eager worker) and a
        # cancel discarded the shell: there is nothing left to return.
        if exc.status_code == 404:
            raise HTTPException(status_code=409, detail="Demo provisioning was cancelled") from exc
        raise


async def _record_claim(session: AsyncSession, project: Project, user_id: uuid.UUID) -> None:
    """File the visitor's ``project.create`` for a ready demo handed out (an extension's pool).

    The seed filed one for the pool's throwaway user, which the claim moved to
    the visitor; it is restamped to now, because the visitor generated the demo
    now, not when the pool seeded it.
    """
    await session.execute(
        update(AuditLog)
        .where(
            AuditLog.project_id == project.id,
            AuditLog.action == "project.create",
            AuditLog.user_id == user_id,
        )
        .values(created_at=datetime.now(tz=UTC))
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def _enqueue_seed_or_503(session: AsyncSession, shell: Project, event: str) -> None:
    """Queue a committed shell's seed; with no worker to reach, fail the shell and answer 503.

    ``event`` names the failure in the log. On return the shell is expired: an
    eager worker may already have moved it on, so the caller reads it fresh.
    """
    try:
        await enqueue_demo_seed(session, shell.id, current_request_id())
    except Exception as exc:
        # No queued job, no seed: say so on the shell rather than leaving it seeding
        # forever. Phase 2 never ran, so there is nothing to roll back.
        logger.warning(
            "%s slug=%s request_id=%s error=enqueue_failed",
            event,
            shell.slug,
            current_request_id() or "-",
            exc_info=exc,
        )
        await _mark_failed(session, shell.id, "The worker could not be reached.")
        raise HTTPException(status_code=503, detail="Demo provisioning is unavailable") from exc
    session.expire(shell)


async def enqueue_demo_seed(
    session: AsyncSession, project_id: uuid.UUID, request_id: str | None
) -> None:
    """Hand phase 2 to the worker. A module attribute, so tests can run it inline.

    ``session`` is unused here; the inline test double seeds on its engine. The
    request id travels with the task, so a seed failure logged on the worker
    still correlates with the request that started it.
    """
    del session
    await enqueue_now(SEED_DEMO_PROJECT, str(project_id), request_id)


async def _mark_failed(session: AsyncSession, project_id: uuid.UUID, error: str) -> None:
    failed = await session.get(Project, project_id)
    if failed is not None:
        failed.generation_status = ProjectGenerationStatus.failed.value
        failed.generation_stage = None
        failed.generation_error = error
        await session.commit()
    await cache.delete_prefix(cache.prefix_projects())


async def _purge_and_recreate(
    session: AsyncSession,
    old: Project,
    *,
    new_id: uuid.UUID,
    created_by: uuid.UUID | None,
    keep: Collection[str] = (),
) -> Project:
    """Swap a demo for an empty ``seeding`` shell, WITHOUT committing.

    The slug, the name, the organization and the memberships carry over; the
    content goes, and so does the audit trail except the actions in ``keep``.
    """
    # Read before the purge, which deletes the row and cascades its memberships.
    replacement = _new_demo_project(
        slug=old.slug, created_by=created_by, organization_id=old.organization_id, name=old.name
    )
    replacement.id = new_id
    grants = await project_member_service.snapshot_grants(session, old.id)
    await _purge_audit_trail(session, old, keep=keep)
    await project_service.purge_project_rows(session, old)
    session.add(replacement)
    await session.flush()
    await project_member_service.restore_grants(session, new_id, grants)
    return replacement


# How recent a ready demo must be for a cancel that found nothing in flight to
# report it as the create it raced (``state="finished"``). Generous next to the
# client's provisioning timeout, so a slow cancel request still says "it
# finished" rather than "nothing happened"; an older demo is some earlier one.
DEMO_CANCEL_FINISHED_WINDOW = timedelta(minutes=10)


async def request_demo_cancel(
    session: AsyncSession, *, created_by: uuid.UUID | None = None
) -> DemoCancelResponse:
    """Flag this user's newest in-flight demo creation to abandon itself.

    Targets only the bound org's non-reset ``seeding`` shells not already
    cancelled. If none is in flight, returns ``state="finished"`` when a demo
    became ready within :data:`DEMO_CANCEL_FINISHED_WINDOW`, else ``"none"``.
    """
    if created_by is None:
        return DemoCancelResponse(cancelled=False, slug=None, state="none")
    # Scope to the bound organization so cancelling in org B cannot touch org A.
    organization_id = require_org_id()

    created = (
        select(Project.id, Project.slug)
        .where(
            Project.is_demo.is_(True),
            Project.created_by_user_id == created_by,
            Project.organization_id == organization_id,
            # A reset's replacement is not a create: cancelling it would delete
            # the demo being reset.
            ~select(AuditLog.id)
            .where(AuditLog.project_id == Project.id, AuditLog.action == "project.reset")
            .exists(),
        )
        .order_by(Project.created_at.desc())
        .limit(1)
    )
    shell = (
        await session.execute(
            created.where(
                Project.generation_status == ProjectGenerationStatus.seeding.value,
                or_(
                    Project.generation_stage.is_(None),
                    Project.generation_stage != DEMO_CANCEL_REQUESTED_STAGE,
                ),
            )
        )
    ).first()
    if shell is not None:
        # Conditional on ``seeding``: the seed may have promoted it since.
        result = await session.execute(
            update(Project)
            .where(
                Project.id == shell.id,
                Project.generation_status == ProjectGenerationStatus.seeding.value,
            )
            .values(generation_stage=DEMO_CANCEL_REQUESTED_STAGE)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        if getattr(result, "rowcount", 0) == 1:
            return DemoCancelResponse(cancelled=True, slug=shell.slug, state="stopped")

    finished = (
        await session.execute(
            created.where(
                Project.generation_status == ProjectGenerationStatus.ready.value,
                Project.created_at >= datetime.now(UTC) - DEMO_CANCEL_FINISHED_WINDOW,
            )
        )
    ).first()
    if finished is not None:
        return DemoCancelResponse(cancelled=False, slug=finished.slug, state="finished")
    return DemoCancelResponse(cancelled=False, slug=None, state="none")


async def _active_seed_project_ids(session: AsyncSession) -> set[uuid.UUID]:
    """Return project IDs with a ``SEED_DEMO_PROJECT`` job still queued or running."""
    rows = await session.scalars(
        select(WorkerJob.args_json).where(
            WorkerJob.task_name == SEED_DEMO_PROJECT.name,
            WorkerJob.status.in_((JOB_STATUS_QUEUED, JOB_STATUS_RUNNING)),
        )
    )
    active: set[uuid.UUID] = set()
    for args in rows.all():
        if isinstance(args, list) and args:
            try:
                active.add(uuid.UUID(str(args[0])))
            except ValueError:
                continue
    return active


async def _live_demo_names(
    session: AsyncSession, created_by: uuid.UUID | None, organization_id: uuid.UUID
) -> list[str]:
    """Return names of live demos counting toward this creator's cap in one org.

    The cap is per organization. Excludes ``failed`` shells and ``seeding``
    shells stalled past :data:`STALLED_SEEDING_HOURS` with no active seed job so
    worker crashes do not permanently consume invisible slots while queued or
    running builds still count.
    """
    if created_by is None:
        return []
    stall_cutoff = datetime.now(tz=UTC) - timedelta(hours=STALLED_SEEDING_HOURS)
    old_seeding = (Project.generation_status == ProjectGenerationStatus.seeding.value) & (
        Project.updated_at < stall_cutoff
    )
    rows = (
        await session.execute(
            select(Project.id, Project.name, old_seeding.label("old_seeding")).where(
                Project.is_demo.is_(True),
                Project.organization_id == organization_id,
                Project.created_by_user_id == created_by,
                Project.generation_status != ProjectGenerationStatus.failed.value,
            )
        )
    ).all()
    active_ids: set[uuid.UUID] | None = None
    names: list[str] = []
    for project_id, name, is_old_seeding in rows:
        if is_old_seeding:
            if active_ids is None:
                active_ids = await _active_seed_project_ids(session)
            if project_id not in active_ids:
                continue
        names.append(name)
    return names


async def _sweep_failed_demo_shells(session: AsyncSession) -> int:
    """Delete expired ``failed`` shells and stalled ``seeding`` shells.

    Commits separately from the calling create so a later seed failure cannot
    resurrect swept shells. A ``seeding`` shell whose job is still queued or
    running in ``worker_jobs`` is not stalled and is kept.
    """
    failed_cutoff = datetime.now(tz=UTC) - timedelta(days=FAILED_SHELL_RETENTION_DAYS)
    stall_cutoff = datetime.now(tz=UTC) - timedelta(hours=STALLED_SEEDING_HOURS)
    stale = list(
        (
            await session.execute(
                select(Project).where(
                    Project.is_demo.is_(True),
                    (
                        (Project.generation_status == ProjectGenerationStatus.failed.value)
                        & (Project.created_at < failed_cutoff)
                    )
                    | (
                        (Project.generation_status == ProjectGenerationStatus.seeding.value)
                        & (Project.updated_at < stall_cutoff)
                    ),
                )
            )
        )
        .scalars()
        .all()
    )
    if any(shell.generation_status == ProjectGenerationStatus.seeding.value for shell in stale):
        active_ids = await _active_seed_project_ids(session)
        stale = [
            shell
            for shell in stale
            if shell.generation_status != ProjectGenerationStatus.seeding.value
            or shell.id not in active_ids
        ]
    if not stale:
        return 0
    for shell in stale:
        # A shell that never became a workspace keeps no trail either: a seed
        # that got as far as writing audit rows must not leave them orphaned.
        await _purge_audit_trail(session, shell)
        await project_service.purge_project_rows(session, shell)
    await session.commit()
    logger.info(
        "%s count=%d slugs=%s failed_cutoff=%s stalled_cutoff=%s",
        DEMO_SHELL_SWEPT_EVENT,
        len(stale),
        ",".join(shell.slug for shell in stale),
        failed_cutoff.isoformat(),
        stall_cutoff.isoformat(),
    )
    await cache.delete_prefix(cache.prefix_projects())
    return len(stale)


async def reset_demo_project(
    session: AsyncSession,
    slug: str,
    *,
    created_by: uuid.UUID | None = None,
    actor: User | None = None,
) -> ProjectResponse:
    """Replace a demo with a fresh ``seeding`` shell under the same slug.

    Drops old rows and audit history in one transaction while preserving name,
    creator, and memberships, then enqueues worker seeding. Records
    ``project.reset`` in the same commit so the worker skips ``project.create``.
    """
    project = await project_lookup.resolve_project(session, slug)
    if not project.is_demo:
        raise HTTPException(status_code=400, detail="Only demo projects can be reset")
    creator = project.created_by_user_id or created_by
    # The purged row's ID keys its cache entries.
    old_project_id = project.id
    # A new id, unlike a rebuilt shell's: it is how the history fill of the demo
    # being replaced finds out that it was reset.
    replacement_id = uuid.uuid4()

    try:
        replacement = await _purge_and_recreate(
            session, project, new_id=replacement_id, created_by=creator
        )
        await plan_branch_lookup.ensure_main_branch_id(session, replacement_id)
        if creator is not None:
            await project_member_service.grant_membership(
                session, project_id=replacement_id, user_id=creator, added_by_user_id=creator
            )
        if actor is not None:
            await audit_service.record(
                session,
                user=actor,
                action="project.reset",
                target_type="project",
                target_id=replacement_id,
                target_name=replacement.name,
                project=replacement,
                payload={"slug": slug, "name": replacement.name, "is_demo": True},
                commit=False,
            )
        await session.commit()
    except Exception as exc:
        logger.warning(
            "%s slug=%s request_id=%s error=%s detail=%s",
            DEMO_RESET_FAILED_EVENT,
            slug,
            current_request_id() or "-",
            type(exc).__name__,
            _db_failure_detail(exc),
            exc_info=exc,
        )
        await session.rollback()
        raise HTTPException(
            status_code=500,
            detail="Demo reset failed. Your existing demo project was left unchanged.",
        ) from exc

    await cache.delete_prefix(cache.prefix_projects())
    await cache.delete_prefix(cache.prefix_data_sources())
    await project_service._invalidate_project_caches(old_project_id)
    await project_service._forget_purged_project(old_project_id)
    await _enqueue_seed_or_503(session, replacement, DEMO_RESET_FAILED_EVENT)
    return await project_service.get_project(session, slug)


async def _purge_audit_trail(
    session: AsyncSession, project: Project, *, keep: Collection[str] = ()
) -> None:
    """Delete the audit rows of a demo being replaced, swept or cancelled. No commit.

    Call it before ``purge_project_rows``, which deletes the demo's own data sources:
    their audit rows carry no project id and are found through those sources.
    Workspace-wide sources keep their trail. It is not part of ``purge_project_rows``
    because a real project's trail must outlive its deletion.
    """
    owned_sources = (
        (await session.execute(select(DataSource.id).where(DataSource.project_id == project.id)))
        .scalars()
        .all()
    )
    scopes: list[ColumnElement[bool]] = [AuditLog.project_id == project.id]
    if owned_sources:
        scopes.append(
            and_(AuditLog.target_type == "data_source", AuditLog.target_id.in_(owned_sources))
        )
    filters: list[ColumnElement[bool]] = [or_(*scopes)]
    if keep:
        # The rows a rebuilt shell keeps (``worker.demo.provision._replace_shell``).
        filters.append(AuditLog.action.not_in(keep))
    await session.execute(delete(AuditLog).where(*filters))


def _constraint_name(orig: object) -> str | None:
    """Read the PostgreSQL constraint name from psycopg or asyncpg driver errors."""
    for candidate in (
        orig,
        getattr(orig, "orig", None),
        getattr(orig, "driver_exception", None),
        getattr(orig, "__cause__", None),
    ):
        if candidate is None:
            continue
        name = getattr(getattr(candidate, "diag", None), "constraint_name", None) or getattr(
            candidate, "constraint_name", None
        )
        if isinstance(name, str) and name:
            return name
    return None


def _db_failure_detail(exc: Exception) -> str:
    """Format server-only diagnostics: the driver error, else the exception text.

    Appends the constraint name from psycopg (``.orig.diag``) or asyncpg
    (unwrapped from SQLAlchemy's ``.orig.orig`` / ``.orig.driver_exception``).
    Logged only; never return to clients.
    """
    orig = getattr(exc, "orig", None)
    if orig is None:
        return str(exc)
    constraint = _constraint_name(orig)
    if constraint:
        return f"{orig} [constraint={constraint}]"
    return str(orig)
