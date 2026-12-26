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

# A shell still `seeding` this long after its last stage began was abandoned
# mid-provision (the worker process died between the phase-1 commit and either
# promotion or the failure marker). Measured from ``updated_at``, which every
# stage the seed enters bumps, so a build that waited in a queue and then ran
# is judged by its progress, not its age. Comfortably above any one stage and
# the 5 min client bound, so an actively-seeding shell never falls inside it.
STALLED_SEEDING_HOURS = 1


def _demo_project_name(taken: Collection[str]) -> str:
    """Distinguishable name per demo, so N demos are not N identical cards.

    The first demo keeps the plain product name; later ones are numbered.
    The number is the lowest one not already used by the
    creator's live demos, NOT their count: after deleting ``Demo Project`` from
    a pair, a count of one would mint a second ``Demo Project 2`` next to the
    survivor. Reusing the freed low number is deliberate.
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
    """The demo's Project row, shared by create and reset so they cannot drift.

    ``organization_id`` is explicit (F20 PR5): the column has no default, and a
    demo must land in the organization it was created or reset in.

    The shell carries the recipe its creator meant to build, so an in-flight
    shell is told apart by build (an extension's pool counts seeding shells of
    its own recipe toward its size). It is only an intent: the worker that
    seeds the shell restamps the recipe it actually ran when it promotes the
    demo (:func:`tripl.worker.demo.provision._seed_and_promote`).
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
    """Start provisioning a demo project; the worker seeds it.

    Phase 1, here: commit a hidden ``seeding`` project shell (the provisioning
    marker) with its creator's membership, then hand the seed to the
    worker. The response is that shell, ``generation_status="seeding"``; the
    client polls the project until it reads ``ready`` or ``failed``.

    Seeding runs tripl's scan and a 23-day metrics replay, a minute or two of
    worker time; on the worker a burst of sign-ups is a queue, not a stalled
    API. Phase 2 — :func:`tripl.worker.demo.provision.finish_demo_provision` —
    leaves no partial demo behind on a failure or a cancel.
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
    """Ask this user's in-flight demo create to abandon itself.

    Runs in its own request while the worker seeds: it flags the
    already-committed shell, which the seed checks before promoting. The create
    may be aborted before its slug reaches the client, so the target is the
    newest seeding shell of this user that a reset did not leave behind and
    that is not cancelled already (it stays ``seeding`` until its next check).
    Returns ``cancelled=False`` when there is none to flag.

    ``state`` then says why: ``finished`` when a demo this user created became
    ready within :data:`DEMO_CANCEL_FINISHED_WINDOW`, so the UI can promise it
    is in the list, and ``none`` otherwise.
    """
    if created_by is None:
        return DemoCancelResponse(cancelled=False, slug=None, state="none")
    # Only the bound organization's demos (F20 PR5): a user in two organizations
    # cancelling under B must neither abort nor be handed back a demo in A.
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


async def _live_demo_names(
    session: AsyncSession, created_by: uuid.UUID | None, organization_id: uuid.UUID
) -> list[str]:
    """Names of the demos this creator currently holds against their cap in one organization.

    The cap is counted per organization (F20 PR5): a user who belongs to two
    organizations holds up to ``MAX_DEMOS_PER_CREATOR`` demos in each, and the
    demos of one organization never block or number the other's.

    One row per demo, so ``len`` is the cap count and the names feed
    :func:`_demo_project_name`.

    Failed shells are residue, not demos. A shell abandoned mid-seed (the process
    died between the phase-1 commit and either promotion or the failure marker)
    is residue too — counting it would let a crash permanently consume a slot the
    user cannot see, let alone free.
    """
    if created_by is None:
        return []
    stall_cutoff = datetime.now(tz=UTC) - timedelta(hours=STALLED_SEEDING_HOURS)
    rows = await session.scalars(
        select(Project.name).where(
            Project.is_demo.is_(True),
            Project.organization_id == organization_id,
            Project.created_by_user_id == created_by,
            Project.generation_status != ProjectGenerationStatus.failed.value,
            (Project.generation_status != ProjectGenerationStatus.seeding.value)
            | (Project.updated_at >= stall_cutoff),
        )
    )
    return list(rows.all())


async def _sweep_failed_demo_shells(session: AsyncSession) -> int:
    """Delete provisioning shells that will never become a workspace.

    Two kinds: ``failed`` shells past the retention window, and ``seeding`` shells
    long past any plausible in-flight provision (~11 s of work, 90 s client
    bound). The stall horizon is hours, so an actively-seeding shell is never in
    range. Committed separately from the create that triggered it, so a later
    seed failure can never resurrect the rows this reclaimed.
    """
    failed_cutoff = datetime.now(tz=UTC) - timedelta(days=FAILED_SHELL_RETENTION_DAYS)
    stall_cutoff = datetime.now(tz=UTC) - timedelta(hours=STALLED_SEEDING_HOURS)
    stale = (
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
    """Replace a demo with a fresh one under the same slug; the worker seeds it.

    The old demo's rows (and its audit trail) are dropped and a ``seeding``
    shell takes its place in one transaction, with the same name, creator and
    memberships; then the seed is handed to the worker exactly as a create
    does, and the shell is returned (``generation_status="seeding"``). The
    client waits on it as on a create. A seed that fails leaves a ``failed``
    shell, as a failed create does.

    ``actor`` files the ``project.reset`` row against the replacement in the
    same commit, so the seed — which may run before this returns — knows it is
    a reset and files no ``project.create`` of its own.
    """
    project = await project_lookup.resolve_project(session, slug)
    if not project.is_demo:
        raise HTTPException(status_code=400, detail="Only demo projects can be reset")
    creator = project.created_by_user_id or created_by
    # The purged row's id keys its cache entries (F20 PR3).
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
    """Drop the audit rows belonging to the demo a reset is about to replace.

    Deliberately HERE and not in ``project_service.purge_project_rows``: for a
    real project the trail is meant to OUTLIVE the delete. ``audit_log.project_id``
    is ``ON DELETE SET NULL`` and ``project_slug`` is denormalized precisely so an
    entry stays readable once its project is gone — "who deleted what" is the
    thing an audit log exists to keep.

    A demo reset is the one delete that RE-USES the slug, so those surviving rows
    do not stay readable — they pile up behind the replacement's name. Two resets
    and three generations of one project's authoring sit in the log, two of them
    describing a project that no longer exists. The rows are not being preserved,
    they are being orphaned in place.

    Note what this does NOT rely on: ``list_entries`` resolves a slug to a project
    and filters on its id now, so the project tab would hide the
    old rows either way. Hiding is not the same as not having — the workspace-wide
    view shows every row on the instance, and that is where three
    generations of a demo would otherwise be on display.

    The demo's own ``data_source.create`` row goes too, and it needs finding by a
    second rule: it deliberately carries no project (its real route records the
    action instance-wide), so an id-scoped delete cannot see it.
    Left behind it would outlive the warehouse it names — ``purge_project_rows``
    drops that DataSource in this same transaction and writes no ``delete``
    counterpart — so every reset would add another creation of a warehouse that
    no longer exists. Only sources this project OWNS are matched, so a
    workspace-global source a reader connected themselves keeps its trail.

    Runs INSIDE the reset transaction, before the purge, so a seeding failure
    rolls the whole thing back and the old demo returns with its trail intact.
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


def _db_failure_detail(exc: Exception) -> str:
    """Server-only diagnostics for a seed failure: the failing DB statement and,
    when present, the violated constraint.

    SQLAlchemy wraps the driver error on ``.orig``; asyncpg exposes the offending
    constraint via ``.orig.diag.constraint_name``. Falls back to the exception's
    own text for non-DB failures. Logged only — never returned to a client.
    """
    orig = getattr(exc, "orig", None)
    if orig is None:
        return str(exc)
    constraint = getattr(getattr(orig, "diag", None), "constraint_name", None)
    if constraint:
        return f"{orig} [constraint={constraint}]"
    return str(orig)
