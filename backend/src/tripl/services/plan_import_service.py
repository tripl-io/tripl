"""Importing a tracking plan from a CSV file: preview what changes, then apply it.

One CSV row is one event, or one property of an event: the event's columns
repeat on each of its property rows. Matching is by name on the requested
branch: an event type by its name or display name, an event by its name within
its type, a property by its name. A blank cell never clears anything: it means
"the file does not say".

The preview and the apply build the same plan from the same file, so what the
preview lists is what the apply writes. The apply refuses a file with any row
error and writes everything in one transaction, so a file is imported whole or
not at all.
"""

import re
import uuid
from dataclasses import dataclass, field

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import cache
from tripl.models.event import Event, EventStatus
from tripl.models.event_change import create_event_change
from tripl.models.event_type import EventType
from tripl.models.organization import OrganizationMember
from tripl.models.project import Project
from tripl.models.user import User
from tripl.models.variable import Variable, VariableType
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.schemas.plan_import import (
    PlanCsvChange,
    PlanCsvCounts,
    PlanCsvPreview,
    PlanCsvRowError,
)
from tripl.services._plan_csv_parse import CsvProblem, CsvRow, parse_plan_csv
from tripl.services.event_service import (
    _get_next_event_order,
    _record_changes,
    _resolve_event_name_format,
    _subscribe_authors_and_owners,
)
from tripl.services.plan_branch_service import resolve_branch_id
from tripl.services.project_access import members_among
from tripl.services.project_lookup import resolve_project
from tripl.services.search_service import _queue_embedding_refresh, _reindex_branch_documents

# The pattern a new property name must match, the same one the property form uses.
_PROPERTY_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


@dataclass
class _TypePlan:
    line: int
    label: str
    existing: EventType | None


@dataclass
class _EventPlan:
    line: int
    name: str
    type_key: str
    existing: Event | None
    description: str | None = None
    description_line: int = 0
    owner_email: str | None = None
    owner_id: uuid.UUID | None = None
    owner_line: int = 0


@dataclass
class _PropertyPlan:
    line: int
    name: str
    existing: Variable | None
    variable_type: VariableType | None = None
    type_line: int = 0


@dataclass
class _EntryPlan:
    line: int
    event_key: tuple[str, str]
    property_key: str
    required: bool | None = None
    required_line: int = 0


@dataclass
class _Plan:
    types: dict[str, _TypePlan] = field(default_factory=dict)
    events: dict[tuple[str, str], _EventPlan] = field(default_factory=dict)
    properties: dict[str, _PropertyPlan] = field(default_factory=dict)
    entries: dict[tuple[tuple[str, str], str], _EntryPlan] = field(default_factory=dict)
    errors: list[CsvProblem] = field(default_factory=list)


@dataclass
class _Context:
    project: Project
    branch_id: uuid.UUID
    types_by_label: dict[str, EventType]
    events_by_key: dict[tuple[uuid.UUID, str], Event]
    variables_by_name: dict[str, Variable]
    #: Each scan identity (``source_name``) and binding to the property claiming it.
    claimed_tokens: dict[str, str]
    owners_by_email: dict[str, uuid.UUID]
    entries: dict[tuple[uuid.UUID, uuid.UUID], VariableEventValueOverride]
    name_formats: dict[uuid.UUID, str | None]


async def _load_context(
    session: AsyncSession, project: Project, branch_id: uuid.UUID, rows: list[CsvRow]
) -> _Context:
    types = (
        (
            await session.execute(
                select(EventType).where(
                    EventType.project_id == project.id, EventType.branch_id == branch_id
                )
            )
        )
        .scalars()
        .all()
    )
    types_by_label: dict[str, EventType] = {}
    # A display name is matched only when no type is NAMED that way.
    for et in types:
        types_by_label.setdefault(et.display_name.strip().lower(), et)
    for et in types:
        types_by_label[et.name.strip().lower()] = et
    referenced_type_ids = {
        types_by_label[row.event_type.lower()].id
        for row in rows
        if row.event_type.lower() in types_by_label
    }
    events_by_key: dict[tuple[uuid.UUID, str], Event] = {}
    if referenced_type_ids:
        events = (
            (
                await session.execute(
                    select(Event).where(
                        Event.project_id == project.id,
                        Event.branch_id == branch_id,
                        Event.event_type_id.in_(referenced_type_ids),
                    )
                )
            )
            .scalars()
            .all()
        )
        for event in events:
            events_by_key.setdefault((event.event_type_id, event.name), event)
    variables = (
        (
            await session.execute(
                select(Variable).where(
                    Variable.project_id == project.id, Variable.branch_id == branch_id
                )
            )
        )
        .scalars()
        .all()
    )
    variables_by_name = {variable.name: variable for variable in variables}
    claimed_tokens: dict[str, str] = {}
    for variable in variables:
        for token in [variable.source_name, *(variable.bindings or [])]:
            if token:
                claimed_tokens.setdefault(token, variable.name)
    emails = {row.owner for row in rows if row.owner}
    owners_by_email: dict[str, uuid.UUID] = {}
    if emails:
        result = await session.execute(
            select(func.lower(User.email), User.id)
            .join(OrganizationMember, OrganizationMember.user_id == User.id)
            .where(
                OrganizationMember.organization_id == project.organization_id,
                func.lower(User.email).in_(emails),
            )
        )
        found = {email: user_id for email, user_id in result.all()}
        # Org membership alone is not enough: an owner the event form would
        # refuse (no access to this project) must not arrive through a CSV.
        allowed = await members_among(session, project.id, set(found.values()))
        owners_by_email = {e: u for e, u in found.items() if u in allowed}
    entries: dict[tuple[uuid.UUID, uuid.UUID], VariableEventValueOverride] = {}
    event_ids = [event.id for event in events_by_key.values()]
    if event_ids:
        result_entries = await session.execute(
            select(VariableEventValueOverride).where(
                VariableEventValueOverride.branch_id == branch_id,
                VariableEventValueOverride.event_id.in_(event_ids),
            )
        )
        for entry in result_entries.scalars().all():
            entries[(entry.event_id, entry.variable_id)] = entry
    name_formats = {
        type_id: await _resolve_event_name_format(session, project.id, type_id)
        for type_id in referenced_type_ids
    }
    return _Context(
        project=project,
        branch_id=branch_id,
        types_by_label=types_by_label,
        events_by_key=events_by_key,
        variables_by_name=variables_by_name,
        claimed_tokens=claimed_tokens,
        owners_by_email=owners_by_email,
        entries=entries,
        name_formats=name_formats,
    )


def _plan_event(plan: _Plan, ctx: _Context, row: CsvRow, type_key: str) -> _EventPlan | None:
    """The row's event, or None (with the reason added to the errors)."""
    type_plan = plan.types[type_key]
    key = (type_key, row.event)
    event_plan = plan.events.get(key)
    if event_plan is None:
        existing_type = type_plan.existing
        existing = ctx.events_by_key.get((existing_type.id, row.event)) if existing_type else None
        if existing is None and existing_type is not None:
            if ctx.name_formats.get(existing_type.id):
                plan.errors.append(
                    CsvProblem(
                        row.line,
                        f"Event type '{existing_type.name}' names its events with a scan "
                        "rule, so a new event needs field values. Add it in the app.",
                    )
                )
                return None
            required_fields = sorted(
                fd.name for fd in existing_type.field_definitions if fd.is_required
            )
            if required_fields:
                plan.errors.append(
                    CsvProblem(
                        row.line,
                        f"Event type '{existing_type.name}' requires the field(s) "
                        f"{', '.join(required_fields)}, which a CSV row cannot set. "
                        "Add this event in the app.",
                    )
                )
                return None
        event_plan = _EventPlan(line=row.line, name=row.event, type_key=type_key, existing=existing)
        plan.events[key] = event_plan
    if row.description:
        if event_plan.description is not None and event_plan.description != row.description:
            plan.errors.append(
                CsvProblem(
                    row.line,
                    f"Event '{row.event}' has a different description on line "
                    f"{event_plan.description_line}.",
                )
            )
            return None
        event_plan.description = row.description
        event_plan.description_line = event_plan.description_line or row.line
    if row.owner:
        owner_id = ctx.owners_by_email.get(row.owner)
        if owner_id is None:
            plan.errors.append(
                CsvProblem(
                    row.line,
                    f"No member of this project has the email '{row.owner}'.",
                )
            )
            return None
        if event_plan.owner_email is not None and event_plan.owner_email != row.owner:
            plan.errors.append(
                CsvProblem(
                    row.line,
                    f"Event '{row.event}' has a different owner on line {event_plan.owner_line}.",
                )
            )
            return None
        event_plan.owner_email = row.owner
        event_plan.owner_id = owner_id
        event_plan.owner_line = event_plan.owner_line or row.line
    return event_plan


def _plan_property(plan: _Plan, ctx: _Context, row: CsvRow) -> _PropertyPlan | None:
    prop = plan.properties.get(row.property)
    if prop is None:
        existing = ctx.variables_by_name.get(row.property)
        if existing is None and not _PROPERTY_NAME.match(row.property):
            plan.errors.append(
                CsvProblem(
                    row.line,
                    f"'{row.property}' is not a valid new property name: use lowercase "
                    "letters, digits and underscores, starting with a letter.",
                )
            )
            return None
        # variable_service._check_binding_conflicts' rule for a new name: the
        # scan hands a shared token to whichever property sorts first, so a new
        # property must not take one another property claims.
        claimant = ctx.claimed_tokens.get(row.property) if existing is None else None
        if claimant is not None:
            plan.errors.append(
                CsvProblem(
                    row.line,
                    f"Name '{row.property}' is already bound to property '{claimant}'; "
                    f"use '{claimant}' or pick another name.",
                )
            )
            return None
        prop = _PropertyPlan(line=row.line, name=row.property, existing=existing)
        plan.properties[row.property] = prop
    if row.property_type is not None:
        current = prop.existing.variable_type if prop.existing else prop.variable_type
        if current is not None and current != row.property_type:
            where = "the plan" if prop.existing else f"line {prop.type_line}"
            plan.errors.append(
                CsvProblem(
                    row.line,
                    f"Property '{row.property}' is {current} in {where}; this row says "
                    f"{row.property_type}. Change a property's type in the app.",
                )
            )
            return None
        if prop.existing is None and prop.variable_type is None:
            prop.variable_type = row.property_type
            prop.type_line = row.line
    return prop


def _build_plan(rows: list[CsvRow], ctx: _Context) -> _Plan:
    plan = _Plan()
    for row in rows:
        existing_type = ctx.types_by_label.get(row.event_type.lower())
        # A type's name and its display name are two spellings of one type.
        type_key = str(existing_type.id) if existing_type else row.event_type.lower()
        if type_key not in plan.types:
            plan.types[type_key] = _TypePlan(
                line=row.line, label=row.event_type, existing=existing_type
            )
        errors_before = len(plan.errors)
        event_plan = _plan_event(plan, ctx, row, type_key)
        if event_plan is None or not row.property:
            continue
        prop = _plan_property(plan, ctx, row)
        if prop is None or len(plan.errors) != errors_before:
            continue
        entry_key = ((type_key, row.event), row.property)
        entry = plan.entries.get(entry_key)
        if entry is None:
            entry = _EntryPlan(
                line=row.line, event_key=(type_key, row.event), property_key=row.property
            )
            plan.entries[entry_key] = entry
        if row.required is not None:
            if entry.required is not None and entry.required != row.required:
                plan.errors.append(
                    CsvProblem(
                        row.line,
                        f"Property '{row.property}' of event '{row.event}' is marked "
                        f"differently on line {entry.required_line}.",
                    )
                )
                continue
            entry.required = row.required
            entry.required_line = entry.required_line or row.line
    return plan


def _existing_entry(
    plan: _Plan, ctx: _Context, entry: _EntryPlan
) -> VariableEventValueOverride | None:
    event = plan.events[entry.event_key].existing
    variable = plan.properties[entry.property_key].existing
    if event is None or variable is None:
        return None
    return ctx.entries.get((event.id, variable.id))


def _changes(plan: _Plan, ctx: _Context) -> list[PlanCsvChange]:
    changes: list[PlanCsvChange] = []
    for type_plan in plan.types.values():
        changes.append(
            PlanCsvChange(
                line=type_plan.line,
                kind="event_type",
                action="skip" if type_plan.existing else "create",
                name=type_plan.existing.name if type_plan.existing else type_plan.label,
                detail="already in the tracking plan" if type_plan.existing else "",
            )
        )
    for event_plan in plan.events.values():
        existing = event_plan.existing
        if existing is None:
            changes.append(
                PlanCsvChange(
                    line=event_plan.line, kind="event", action="create", name=event_plan.name
                )
            )
            continue
        changed = []
        if event_plan.description is not None and event_plan.description != existing.description:
            changed.append("description")
        if event_plan.owner_id is not None and event_plan.owner_id != existing.owner_id:
            changed.append("owner")
        changes.append(
            PlanCsvChange(
                line=event_plan.line,
                kind="event",
                action="update" if changed else "skip",
                name=event_plan.name,
                detail=", ".join(changed) if changed else "no changes",
            )
        )
    for prop in plan.properties.values():
        changes.append(
            PlanCsvChange(
                line=prop.line,
                kind="property",
                action="skip" if prop.existing else "create",
                name=prop.name,
                detail=(
                    "already in the tracking plan"
                    if prop.existing
                    else (prop.variable_type or VariableType.string).value
                ),
            )
        )
    for entry in plan.entries.values():
        current = _existing_entry(plan, ctx, entry)
        name = f"{entry.event_key[1]} / {entry.property_key}"
        if current is None:
            changes.append(
                PlanCsvChange(
                    line=entry.line,
                    kind="event_property",
                    action="create",
                    name=name,
                    detail="required" if entry.required else "optional",
                )
            )
        elif entry.required is not None and entry.required != current.required:
            changes.append(
                PlanCsvChange(
                    line=entry.line,
                    kind="event_property",
                    action="update",
                    name=name,
                    detail="now required" if entry.required else "now optional",
                )
            )
        else:
            changes.append(
                PlanCsvChange(
                    line=entry.line,
                    kind="event_property",
                    action="skip",
                    name=name,
                    detail="no changes",
                )
            )
    changes.sort(key=lambda change: change.line)
    return changes


async def _prepare(
    session: AsyncSession, slug: str, text: str, branch_id: uuid.UUID | None
) -> tuple[_Plan, _Context, PlanCsvPreview]:
    parsed = parse_plan_csv(text)
    project = await resolve_project(session, slug)
    resolved_branch_id = await resolve_branch_id(session, project.id, branch_id)
    ctx = await _load_context(session, project, resolved_branch_id, parsed.rows)
    plan = _build_plan(parsed.rows, ctx)
    changes = _changes(plan, ctx)
    errors = sorted([*parsed.problems, *plan.errors], key=lambda problem: problem.line)
    counts = PlanCsvCounts(
        create=sum(1 for change in changes if change.action == "create"),
        update=sum(1 for change in changes if change.action == "update"),
        skip=sum(1 for change in changes if change.action == "skip"),
    )
    preview = PlanCsvPreview(
        rows=parsed.row_count,
        changes=changes,
        errors=[PlanCsvRowError(line=error.line, message=error.message) for error in errors],
        counts=counts,
        can_apply=not errors and (counts.create + counts.update) > 0,
    )
    return plan, ctx, preview


async def preview_plan_csv(
    session: AsyncSession, slug: str, text: str, branch_id: uuid.UUID | None = None
) -> PlanCsvPreview:
    _, _, preview = await _prepare(session, slug, text, branch_id)
    return preview


async def apply_plan_csv(
    session: AsyncSession,
    slug: str,
    text: str,
    branch_id: uuid.UUID | None = None,
    *,
    user_id: uuid.UUID | None = None,
) -> PlanCsvPreview:
    """Write what the preview lists, all of it or none of it."""
    is_main = branch_id is None
    plan, ctx, preview = await _prepare(session, slug, text, branch_id)
    if preview.errors:
        raise HTTPException(
            status_code=422,
            detail=(
                f"The file has {len(preview.errors)} row error(s), so nothing was imported. "
                "Preview it to see them."
            ),
        )
    project_id = ctx.project.id
    try:
        await _write(session, plan, ctx, user_id=user_id)
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="The tracking plan changed while importing. Preview the file again.",
        ) from exc
    _, ai_config = await _reindex_branch_documents(
        session, project_id=project_id, branch_id=ctx.branch_id, slug=slug
    )
    await session.commit()
    await _queue_embedding_refresh(project_id, ctx.branch_id, ai_config=ai_config)
    if is_main:
        await cache.delete_prefix(cache.prefix_event_types(project_id))
        await cache.delete_prefix(cache.prefix_projects())
    return preview.model_copy(update={"applied": True, "can_apply": False})


async def _write(
    session: AsyncSession, plan: _Plan, ctx: _Context, *, user_id: uuid.UUID | None
) -> None:
    project_id = ctx.project.id
    branch_id = ctx.branch_id
    type_ids: dict[str, uuid.UUID] = {}
    max_type_order = await session.scalar(
        select(func.max(EventType.order)).where(
            EventType.project_id == project_id, EventType.branch_id == branch_id
        )
    )
    next_type_order = (max_type_order or 0) + 1
    for type_key, type_plan in plan.types.items():
        if type_plan.existing is not None:
            type_ids[type_key] = type_plan.existing.id
            continue
        et = EventType(
            project_id=project_id,
            branch_id=branch_id,
            name=type_plan.label,
            display_name=type_plan.label,
            description="",
            order=next_type_order,
        )
        next_type_order += 1
        session.add(et)
        await session.flush()
        type_ids[type_key] = et.id

    variable_ids: dict[str, uuid.UUID] = {}
    for name, prop in plan.properties.items():
        if prop.existing is not None:
            variable_ids[name] = prop.existing.id
            continue
        variable = Variable(
            project_id=project_id,
            branch_id=branch_id,
            name=name,
            variable_type=(prop.variable_type or VariableType.string).value,
            description="",
            allowed_values=[],
            bindings=[],
        )
        session.add(variable)
        await session.flush()
        variable_ids[name] = variable.id

    event_ids: dict[tuple[str, str], uuid.UUID] = {}
    created: list[tuple[Event, uuid.UUID | None]] = []
    order = await _get_next_event_order(session, project_id, branch_id)
    for key, event_plan in plan.events.items():
        existing = event_plan.existing
        if existing is not None:
            event_ids[key] = existing.id
            old: dict[str, object] = {}
            new: dict[str, object] = {}
            if (
                event_plan.description is not None
                and event_plan.description != existing.description
            ):
                old["description"] = existing.description
                new["description"] = event_plan.description
                existing.description = event_plan.description
            if event_plan.owner_id is not None and event_plan.owner_id != existing.owner_id:
                old["owner_id"] = existing.owner_id
                new["owner_id"] = event_plan.owner_id
                existing.owner_id = event_plan.owner_id
            if new:
                _record_changes(
                    session, event=existing, old_values=old, new_values=new, user_id=user_id
                )
            continue
        event = Event(
            project_id=project_id,
            branch_id=branch_id,
            event_type_id=type_ids[event_plan.type_key],
            name=event_plan.name,
            title="",
            description=event_plan.description or "",
            order=order,
            status=EventStatus.draft,
            owner_id=event_plan.owner_id,
            reviewed=False,
            metric_breakdown_columns=[],
        )
        order += 1
        session.add(event)
        await session.flush()
        event_ids[key] = event.id
        created.append((event, event_plan.owner_id))
        session.add(
            create_event_change(
                event_id=event.id,
                user_id=user_id,
                field="created",
                old_value=None,
                new_value=event.name,
            )
        )
    if created:
        await _subscribe_authors_and_owners(session, project_id, created, author_id=user_id)

    for entry in plan.entries.values():
        current = _existing_entry(plan, ctx, entry)
        if current is None:
            session.add(
                VariableEventValueOverride(
                    project_id=project_id,
                    branch_id=branch_id,
                    variable_id=variable_ids[entry.property_key],
                    event_id=event_ids[entry.event_key],
                    values=None,
                    required=bool(entry.required),
                )
            )
        elif entry.required is not None and entry.required != current.required:
            current.required = entry.required
