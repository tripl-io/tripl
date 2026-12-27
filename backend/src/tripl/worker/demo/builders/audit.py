"""Audit builder: backfill ``AuditLog`` rows for objects authored by the demo recipe.

Runs last in ``finish_authored_content`` (after the provisioning pipeline and
branches builder) and records only objects that already exist, attributed to
``ctx.created_by``. Every project-scoped action matches the Audit tab filter;
``data_source.create`` is instance-scoped (no project) to match its API route.

Event rows derive from real rows: ``event.create`` uses ``event.created_at``,
and ``event.update`` groups ``EventChange`` edits (skipping ``created``) by
``(event, created_at)`` so one multi-field PATCH produces one audit row.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.audit_log import AuditLog
from tripl.models.data_source import DataSource
from tripl.models.doc_file import DocFile
from tripl.models.event import Event
from tripl.models.event_change import EventChange
from tripl.models.event_type_owner import EventTypeOwner
from tripl.models.event_type_relation import EventTypeRelation
from tripl.models.fact_table import FactTable
from tripl.models.metric_definition import MetricDefinition
from tripl.models.plan_branch import BranchKind, BranchStatus, PlanBranch
from tripl.models.plan_branch_reviewer import PlanBranchReviewer
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.user import User
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.worker.demo.constants import CHANGED_EVENT_NAME
from tripl.worker.demo.context import DemoContext

# Entries with no instant of their own are spread backwards from an anchor so the
# log has a real chronology (schema first, then sources, then alerting) instead of
# N rows sharing one timestamp.
_ENTRY_SPACING = timedelta(minutes=7)
_SOURCE_NOTE = "Seeded by the demo recipe — no real change was made to a warehouse."


@dataclass(frozen=True)
class _Entry:
    action: str
    target_type: str
    target_id: uuid.UUID | None
    target_name: str
    # Merged UNDER the demo marker, so a payload key can never displace the
    # ``demo_seed`` flag the demo docs promise every seeded row carries. Values
    # must already be JSON primitives: writing ``AuditLog`` directly bypasses
    # ``audit_service._jsonable``, so a stray UUID or datetime raises at flush.
    payload: dict[str, object] | None = None
    # Stamped only on the rows the recipe really authored ON the feature branch.
    # ``audit_service.record`` reads the branch off a request-scoped contextvar,
    # so a branch row carries both halves or neither; main is spelled as their
    # ABSENCE, which is why every other entry leaves these unset.
    branch_id: uuid.UUID | None = None
    branch_name: str = ""
    # False for workspace-level ``data_source.create``, matching
    # ``api/v1/data_sources.py`` which records no project on that action.
    project_scoped: bool = True


def _plan_entries(ctx: DemoContext) -> list[_Entry]:
    """One creation entry per authored schema object, in authoring order."""
    entries = [
        _Entry("event_type.create", "event_type", type_id, name)
        for name, type_id in ctx.event_type_ids.items()
    ]
    entries += [
        # Match ``api/v1/fields.py``: ``target_type="field_definition"`` and
        # the bare field name rather than the ``<event_type>.<field>`` map key.
        _Entry("field.create", "field_definition", field_id, key.split(".", 1)[-1])
        for key, field_id in ctx.field_ids.items()
    ]
    entries += [
        _Entry("meta_field.create", "meta_field", meta_id, name)
        for name, meta_id in ctx.meta_field_ids.items()
    ]
    entries += [
        _Entry("variable.create", "variable", variable_id, name)
        for name, variable_id in ctx.variable_ids.items()
    ]
    return entries


async def _authored_plan_entries(session: AsyncSession, ctx: DemoContext) -> list[_Entry]:
    """Build entries for authored relations, event-type owners, and variable overrides.

    Uses each route's exact ``target_type`` and ``target_name`` (empty string
    for relations and owner grants, variable name for overrides).
    """
    entries: list[_Entry] = []
    relation = (
        await session.execute(
            select(EventTypeRelation)
            .where(
                EventTypeRelation.project_id == ctx.project_id,
                EventTypeRelation.branch_id == ctx.branch_id,
            )
            .order_by(EventTypeRelation.id)
        )
    ).scalars()
    for row in relation:
        entries.append(
            _Entry(
                "relation.create",
                "relation",
                row.id,
                "",
                payload={
                    "source_event_type_id": str(row.source_event_type_id),
                    "target_event_type_id": str(row.target_event_type_id),
                    "source_field_id": str(row.source_field_id),
                    "target_field_id": str(row.target_field_id),
                },
            )
        )
    owners = (
        await session.execute(
            # Scoped to the ids the plan builder published, NOT to the project:
            # the branches builder deep-copies the plan, and a project-wide
            # select would file a second grant naming a branch copy nobody
            # granted anything on — the trap ``_authored_events`` documents.
            select(EventTypeOwner)
            .where(EventTypeOwner.event_type_id.in_(list(ctx.event_type_ids.values())))
            .order_by(EventTypeOwner.event_type_id, EventTypeOwner.user_id)
        )
    ).scalars()
    entries += [
        _Entry(
            "event_type.add_owner",
            "event_type",
            owner.event_type_id,
            "",
            payload={"user_id": str(owner.user_id)},
        )
        for owner in owners
    ]
    overrides = (
        await session.execute(
            select(VariableEventValueOverride)
            .where(
                VariableEventValueOverride.project_id == ctx.project_id,
                VariableEventValueOverride.branch_id == ctx.branch_id,
            )
            .order_by(VariableEventValueOverride.variable_id, VariableEventValueOverride.event_id)
        )
    ).scalars()
    variable_names = {value: key for key, value in ctx.variable_ids.items()}
    event_names = {value: key for key, value in ctx.event_ids.items()}
    entries += [
        _Entry(
            "variable.override_set",
            "variable",
            override.variable_id,
            # The VARIABLE's name, which is what the route files: the target IS
            # the variable, and the event belongs in the payload beside it.
            variable_names.get(override.variable_id, ""),
            payload={
                "event_id": str(override.event_id),
                "event_name": event_names.get(override.event_id, ""),
                **_override_upsert_body(override),
            },
        )
        for override in overrides
    ]
    return entries


def _override_upsert_body(override: VariableEventValueOverride) -> dict[str, object]:
    """Build the override payload matching ``upsert_event_override`` (unset keys omitted)."""
    body: dict[str, object] = {}
    if override.values is not None:
        body["values"] = list(override.values)
    if override.required:
        body["required"] = True
    return body


async def _catalog_entries(session: AsyncSession, ctx: DemoContext) -> list[_Entry]:
    """The fact table and the catalog metrics the recipe authors.

    Ordered by name so two seeds assign the same timestamps; the fact table
    first, because a metric that reads it could not have been defined before it
    existed.
    """
    entries: list[_Entry] = []
    if ctx.fact_table_id is not None:
        fact_table = await session.get(FactTable, ctx.fact_table_id)
        if fact_table is not None:
            entries.append(
                _Entry("fact_table.create", "fact_table", fact_table.id, fact_table.name)
            )
    metrics = (
        await session.execute(
            select(MetricDefinition)
            .where(MetricDefinition.project_id == ctx.project_id)
            .order_by(MetricDefinition.name, MetricDefinition.id)
        )
    ).scalars()
    entries += [
        _Entry("metric_definition.create", "metric_definition", metric.id, metric.name)
        for metric in metrics
    ]
    return entries


async def _branch_entries(session: AsyncSession, ctx: DemoContext) -> list[tuple[_Entry, datetime]]:
    """Build dated audit entries for each working branch's lifecycle and edit.

    Uses each row's own timestamp. Only the branch-side event edit sets
    ``branch_id``/``branch_name``; creating, reviewing, and merging are
    main-plan actions matching ``api/v1/plan_branches.py``.
    """
    working = (
        (
            await session.execute(
                select(PlanBranch)
                .where(
                    PlanBranch.project_id == ctx.project_id,
                    PlanBranch.kind == BranchKind.working.value,
                )
                .order_by(PlanBranch.created_at, PlanBranch.id)
            )
        )
        .scalars()
        .all()
    )
    entries: list[tuple[_Entry, datetime]] = []
    for branch in working:
        entries.append(
            (
                _Entry("plan_branch.create", "plan_branch", branch.id, branch.name),
                branch.created_at,
            )
        )
        if branch.status == BranchStatus.merged.value and branch.merged_at is not None:
            entries.append(
                (
                    _Entry(
                        "plan_branch.merge",
                        "plan_branch",
                        branch.id,
                        branch.name,
                        payload={"status": branch.status},
                    ),
                    branch.merged_at,
                )
            )
            continue
        entries += await _open_branch_entries(session, ctx, branch)
    return entries


async def _open_branch_entries(
    session: AsyncSession, ctx: DemoContext, branch: PlanBranch
) -> list[tuple[_Entry, datetime]]:
    entries: list[tuple[_Entry, datetime]] = []
    edited = (
        (
            await session.execute(
                select(Event).where(
                    Event.project_id == ctx.project_id,
                    Event.branch_id == branch.id,
                    Event.name == CHANGED_EVENT_NAME,
                )
            )
        )
        .scalars()
        .first()
    )
    if edited is not None:
        entries.append(
            (
                _Entry(
                    "event.update",
                    "event",
                    edited.id,
                    edited.name,
                    payload={
                        "description": edited.description,
                        "field_values_replaced": False,
                        "meta_values_replaced": False,
                    },
                    branch_id=branch.id,
                    branch_name=branch.name,
                ),
                edited.updated_at,
            )
        )
    reviewers = (
        (
            await session.execute(
                select(PlanBranchReviewer)
                .where(PlanBranchReviewer.branch_id == branch.id)
                .order_by(PlanBranchReviewer.created_at, PlanBranchReviewer.id)
            )
        )
        .scalars()
        .all()
    )
    entries += [
        (
            # The real route records an empty target name for this action.
            _Entry(
                "plan_branch.add_reviewer",
                "plan_branch",
                branch.id,
                "",
                payload={"user_id": str(reviewer.user_id)},
            ),
            reviewer.created_at,
        )
        for reviewer in reviewers
    ]
    return entries


async def _alerting_entries(session: AsyncSession, ctx: DemoContext) -> list[_Entry]:
    destinations = (
        (
            await session.execute(
                # Order by ``(name, id)`` for deterministic timestamps across
                # seeds: rows inserted in one seed share ``now()``.
                select(AlertDestination)
                .where(AlertDestination.project_id == ctx.project_id)
                .order_by(AlertDestination.name, AlertDestination.id)
            )
        )
        .scalars()
        .all()
    )
    # Rules hang off a destination, not off the project, so scope them through
    # the destinations just read.
    destination_ids = [row.id for row in destinations]
    rules = (
        (
            (
                await session.execute(
                    # By name, for the reason the destination order gives above.
                    select(AlertRule)
                    .where(AlertRule.destination_id.in_(destination_ids))
                    .order_by(AlertRule.name, AlertRule.id)
                )
            )
            .scalars()
            .all()
        )
        if destination_ids
        else []
    )
    return [
        _Entry("alert_destination.create", "alert_destination", row.id, row.name)
        for row in destinations
    ] + [_Entry("alert_rule.create", "alert_rule", row.id, row.name) for row in rules]


async def _authored_events(session: AsyncSession, ctx: DemoContext) -> list[Event]:
    """Return main-branch authored events oldest first.

    Filters by ``ctx.event_ids`` rather than ``project_id`` so deep-copied
    feature-branch events from ``build_branches`` are excluded.
    """
    if not ctx.event_ids:
        return []
    rows = (
        (await session.execute(select(Event).where(Event.id.in_(list(ctx.event_ids.values())))))
        .scalars()
        .all()
    )
    return sorted(rows, key=lambda event: (event.created_at, event.id))


def _event_creation_entries(events: list[Event]) -> list[tuple[_Entry, datetime]]:
    """Build ``event.create`` entries dated from each event's ``created_at``.

    Matches the detail page's creation timestamp and keeps creations before edits.
    """
    return [
        (_Entry("event.create", "event", event.id, event.name), event.created_at)
        for event in events
    ]


async def _event_edit_entries(
    session: AsyncSession,
    events: list[Event],
) -> list[tuple[_Entry, datetime]]:
    """Derive ``event.update`` entries from seeded ``EventChange`` rows.

    Groups by ``(event_id, created_at)`` so one multi-field PATCH emits one
    audit row, skips ``field == "created"``, and keeps text values verbatim.
    """
    names = {event.id: event.name for event in events}
    if not names:
        return []
    changes = (
        (
            await session.execute(
                select(EventChange)
                .where(EventChange.event_id.in_(list(names)))
                .order_by(EventChange.created_at, EventChange.id)
            )
        )
        .scalars()
        .all()
    )

    grouped: dict[tuple[uuid.UUID, datetime], dict[str, object]] = defaultdict(dict)
    for change in changes:
        # ``created`` is not an edit. The activity builder files one per event,
        # because that is what ``create_event`` does, and ``event.create`` above
        # already records the same act — without this every event would carry
        # both an ``event.create`` and an ``event.update`` at the same instant,
        # for one creation.
        if change.event_id in names and change.field != "created":
            grouped[(change.event_id, change.created_at)][change.field] = change.new_value

    return [
        (
            _Entry(
                "event.update",
                "event",
                event_id,
                names[event_id],
                payload={
                    **fields,
                    # The two booleans a real PATCH always files. False here: the
                    # seeded edits change scalar fields, never a value list.
                    "field_values_replaced": False,
                    "meta_values_replaced": False,
                },
            ),
            at,
        )
        for (event_id, at), fields in grouped.items()
    ]


async def _doc_entries(session: AsyncSession, ctx: DemoContext) -> list[tuple[_Entry, datetime]]:
    """A ``doc.create`` per project doc, at the doc's own ``created_at``."""
    docs = (
        (
            await session.execute(
                select(DocFile)
                .where(DocFile.project_id == ctx.project_id)
                .order_by(DocFile.created_at, DocFile.id)
            )
        )
        .scalars()
        .all()
    )
    return [
        (
            _Entry(
                "doc.create",
                "doc",
                doc.id,
                doc.path,
                payload={"scope": "project", "path": doc.path, "revision": doc.revision},
            ),
            doc.created_at,
        )
        for doc in docs
    ]


def _spread_backwards(entries: list[_Entry], *, until: datetime) -> list[tuple[_Entry, datetime]]:
    """Space entries backwards from ``until``, oldest first, newest last."""
    total = len(entries)
    return [
        (entry, until - _ENTRY_SPACING * (total - index)) for index, entry in enumerate(entries)
    ]


async def build_audit(session: AsyncSession, ctx: DemoContext) -> None:
    project = await session.get(Project, ctx.project_id)
    if project is None:
        return
    # The creator is the only real user in the seed; without one there is nobody
    # to attribute the trail to, so record nothing rather than invent an actor.
    user = await session.get(User, ctx.created_by) if ctx.created_by else None
    if user is None:
        return

    events = await _authored_events(session, ctx)

    operations: list[_Entry] = []
    if ctx.data_source_id is not None:
        data_source = await session.get(DataSource, ctx.data_source_id)
        if data_source is not None:
            operations.append(
                _Entry(
                    "data_source.create",
                    "data_source",
                    data_source.id,
                    # Read ``data_source.name`` from the seeded row to match the route.
                    data_source.name,
                    project_scoped=False,
                )
            )
    if ctx.scan_config_id is not None:
        scan_config = await session.get(ScanConfig, ctx.scan_config_id)
        if scan_config is not None:
            operations.append(
                _Entry("scan_config.create", "scan_config", scan_config.id, scan_config.name)
            )
    operations += await _catalog_entries(session, ctx)
    operations += await _alerting_entries(session, ctx)
    branch_entries = await _branch_entries(session, ctx)

    # Two anchors, because the schema had to exist before the events that use it.
    # The schema trail ends where the OLDEST event begins — derived from the data
    # rather than copied from plan.py's stagger window, so the ordering survives
    # whatever that window becomes. Connecting a warehouse and setting up alerting
    # are dated up to the generation instant, which is when they really happened,
    # and end before the feature branch opens, which carries its own instants.
    schema_until = events[0].created_at if events else ctx.now
    operations_until = min((at for _entry, at in branch_entries), default=ctx.now)
    plan_entries = _plan_entries(ctx) + await _authored_plan_entries(session, ctx)
    dated = _spread_backwards(plan_entries, until=schema_until)
    dated += _spread_backwards(operations, until=operations_until)
    dated += branch_entries
    dated += _event_creation_entries(events)
    dated += await _event_edit_entries(session, events)
    dated += await _doc_entries(session, ctx)

    for entry, created_at in dated:
        session.add(
            AuditLog(
                user_id=user.id,
                user_email=user.email,
                # Both halves together: the id is what a purge finds the row by,
                # the slug is what the Audit tab filters on. An instance-scoped
                # row carries neither, exactly as its real route records it.
                project_id=project.id if entry.project_scoped else None,
                project_slug=project.slug if entry.project_scoped else "",
                # Always set ``organization_id`` to the demo's organization so
                # instance-scoped rows do not fall into the default org's feed.
                organization_id=project.organization_id,
                # Only the branch-side event edit carries ``branch_id``/``branch_name``;
                # main-plan rows leave both unset to match ``audit_service.record``.
                branch_id=entry.branch_id,
                branch_name=entry.branch_name,
                action=entry.action,
                target_type=entry.target_type,
                target_id=entry.target_id,
                target_name=entry.target_name,
                created_at=created_at,
                payload={**(entry.payload or {}), "demo_seed": True, "note": _SOURCE_NOTE},
            )
        )
    await session.flush()
