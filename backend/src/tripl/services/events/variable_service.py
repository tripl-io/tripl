import re
import uuid

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from tripl.core.property_drift import effective_threshold
from tripl.core.property_schema import PropertySchemaError, check_schema_matches_type
from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_meta_value import EventMetaValue
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import (
    VariableEventValueOverride,
    copy_override_values,
)
from tripl.models.variable_value import VariableValue
from tripl.schemas.variable import (
    BINDING_PATTERN,
    EventPropertyResponse,
    VariableBulkDelete,
    VariableBulkUpdate,
    VariableCreate,
    VariableEventOverrideUpsert,
    VariableUpdate,
)
from tripl.services.events import variable_retirement_service
from tripl.services.events.allowed_values import merge_allowed_values
from tripl.services.events.variable_value_service import attach_variable_summaries
from tripl.services.plan.plan_branch_lookup import resolve_branch_id
from tripl.services.projects.project_lookup import resolve_project_id
from tripl.services.search.search_service import reindex_project_branch

# Strict name for NEW names (create + actual renames). Legacy scan-created
# dotted names stay valid as long as they are not being changed.
_STRICT_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")

# Page size used when a caller does not pass one; mirrors the router default so
# service-level callers get the same bounded read as HTTP clients.
DEFAULT_LIST_LIMIT = 200


async def _check_binding_conflicts(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
    bindings: list[str],
    exclude_variable_id: uuid.UUID | None = None,
    name: str | None = None,
) -> None:
    """Raise 409 if another variable on the branch claims a new binding or name.

    Scan adoption matches ``name``, ``bindings`` and ``source_name``, so a shared
    token makes attribution ambiguous. A renamed variable keeps its
    ``source_name``, so that name stays claimed. The new ``name`` is not compared
    with other names: the caller checks for a duplicate.
    """
    if not bindings and name is None:
        return
    result = await session.execute(
        select(Variable).where(Variable.project_id == project_id, Variable.branch_id == branch_id)
    )
    wanted = set(bindings)
    for other in result.scalars().all():
        if exclude_variable_id is not None and other.id == exclude_variable_id:
            continue
        claimed = set(other.bindings or [])
        if other.source_name:
            claimed.add(other.source_name)
        clash = wanted & (claimed | {other.name})
        if clash:
            raise HTTPException(
                status_code=409,
                detail=f"Binding '{sorted(clash)[0]}' is already used by property '{other.name}'",
            )
        if name is not None and name in claimed:
            raise HTTPException(
                status_code=409,
                detail=f"Name '{name}' is already bound to property '{other.name}'",
            )


async def list_variables(
    session: AsyncSession,
    slug: str,
    branch_id: uuid.UUID | None = None,
    *,
    offset: int = 0,
    limit: int = DEFAULT_LIST_LIMIT,
    usage: str | None = None,
) -> tuple[list[Variable], int]:
    """Return one page of branch variables and the untruncated total.

    ``attach_variable_summaries`` runs only for the page. ``usage`` uses
    ``core.variable_retirement`` (not ``event_count == 0``) because unobserved
    variables can still be referenced by a live event's ``${token}``.
    """
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    scope: list[ColumnElement[bool]] = [
        Variable.project_id == project_id,
        Variable.branch_id == branch_id,
    ]

    if usage in {"used", "unused"}:
        plan = await variable_retirement_service.plan_project_retirement(
            session, project_id=project_id, branch_id=branch_id
        )
        # An empty retirable set needs no special case in ``in_`` or ``not_in``.
        # ``plan.retirable`` is computed in Python, so it is a literal id list. The
        # query fails above asyncpg's limit of 32767 bind parameters.
        scope.append(
            Variable.id.in_(plan.retirable)
            if usage == "unused"
            else Variable.id.not_in(plan.retirable)
        )

    total = await session.scalar(select(func.count(Variable.id)).where(*scope)) or 0
    result = await session.execute(
        select(Variable).where(*scope).order_by(Variable.name).offset(offset).limit(limit)
    )
    variables = list(result.scalars().all())
    await attach_variable_summaries(session, variables)
    return variables, total


async def create_variable(
    session: AsyncSession,
    slug: str,
    data: VariableCreate,
    branch_id: uuid.UUID | None = None,
) -> Variable:
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    existing = await session.execute(
        select(Variable).where(
            Variable.project_id == project_id,
            Variable.branch_id == branch_id,
            Variable.name == data.name,
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="Property with this name already exists")
    await _check_binding_conflicts(
        session,
        project_id=project_id,
        branch_id=branch_id,
        bindings=data.bindings,
        name=data.name,
    )
    var = Variable(**data.model_dump(), project_id=project_id, branch_id=branch_id)
    session.add(var)
    await session.commit()
    await session.refresh(var)
    await reindex_project_branch(session, project_id=project_id, branch_id=branch_id, slug=slug)
    return var


async def rewrite_variable_token_references(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
    old_name: str,
    new_name: str,
) -> None:
    """Rewrite ``${old_name}`` to ``${new_name}`` across one branch's values.

    Shared by ``update_variable``, ``plan_branch_revert_service`` and
    ``plan_branch_update_apply``. Updates both ``EventFieldValue`` and ``EventMetaValue``.
    Ignores ``is_authored``: a rename must also reach values a person typed.
    """
    old_ref = f"${{{old_name}}}"
    new_ref = f"${{{new_name}}}"

    fv_result = await session.execute(
        select(EventFieldValue)
        .join(Event, EventFieldValue.event_id == Event.id)
        .where(
            Event.project_id == project_id,
            Event.branch_id == branch_id,
            EventFieldValue.value.contains(old_ref),
        )
    )
    for fv in fv_result.scalars().all():
        fv.value = fv.value.replace(old_ref, new_ref)

    mv_result = await session.execute(
        select(EventMetaValue)
        .join(Event, EventMetaValue.event_id == Event.id)
        .where(
            Event.project_id == project_id,
            Event.branch_id == branch_id,
            EventMetaValue.value.contains(old_ref),
        )
    )
    for mv in mv_result.scalars().all():
        mv.value = mv.value.replace(old_ref, new_ref)


async def update_variable(
    session: AsyncSession,
    slug: str,
    variable_id: uuid.UUID,
    data: VariableUpdate,
    branch_id: uuid.UUID | None = None,
) -> tuple[Variable, str]:
    """Patch one variable and return ``(variable, previous_name)``.

    ``previous_name`` lets the router detect renames and record the replaced
    token name in the audit log.
    """
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    result = await session.execute(
        select(Variable).where(
            Variable.id == variable_id,
            Variable.project_id == project_id,
            Variable.branch_id == branch_id,
        )
    )
    var = result.scalar_one_or_none()
    if not var:
        raise HTTPException(status_code=404, detail="Property not found")
    previous_name = var.name
    update_data = data.model_dump(exclude_unset=True)
    # Only what the update ADDS is judged: the edit form resends the stored
    # bindings, which the scan may have written in a grammar the strict pattern
    # refuses, or which may predate a conflict rule.
    added_bindings: list[str] = []
    if "bindings" in update_data and update_data["bindings"] is not None:
        stored = set(var.bindings or [])
        added_bindings = [b for b in update_data["bindings"] if b not in stored]
        for binding in added_bindings:
            if not BINDING_PATTERN.match(binding):
                raise HTTPException(status_code=422, detail=f"Invalid binding path: {binding!r}")
    renamed_to = (
        update_data["name"] if "name" in update_data and update_data["name"] != var.name else None
    )
    if added_bindings or renamed_to is not None:
        await _check_binding_conflicts(
            session,
            project_id=project_id,
            branch_id=branch_id,
            bindings=added_bindings,
            exclude_variable_id=var.id,
            name=renamed_to,
        )
    # The two halves of the type are judged together, whichever one the patch
    # touches: a type change against the stored schema is as wrong as a schema
    # against the stored type.
    if "variable_type" in update_data or "json_schema" in update_data:
        try:
            check_schema_matches_type(
                update_data.get("variable_type", var.variable_type),
                update_data.get("json_schema", var.json_schema),
            )
        except PropertySchemaError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
    if "name" in update_data and update_data["name"] != var.name:
        if not _STRICT_NAME_PATTERN.match(update_data["name"]):
            raise HTTPException(
                status_code=422,
                detail="Property names must be lowercase letters, digits and underscores"
                " (bind data paths via 'bindings' instead of dotted names)",
            )
        dup = await session.execute(
            select(Variable).where(
                Variable.project_id == project_id,
                Variable.branch_id == branch_id,
                Variable.name == update_data["name"],
            )
        )
        if dup.scalar_one_or_none():
            raise HTTPException(status_code=409, detail="Property with this name already exists")

        # Carry the name change through every stored ``${old_name}``. Called
        # HERE, before the ``setattr`` loop below writes the new name, because
        # the helper reads the branch's values against the name the row still
        # holds — the same ordering ``plan_branch_revert_service`` keeps when it
        # moves the name back.
        await rewrite_variable_token_references(
            session,
            project_id=project_id,
            branch_id=branch_id,
            old_name=var.name,
            new_name=update_data["name"],
        )

    # ``excluded_from_scans`` preserves ``VariableValue`` rows so exclusion is
    # reversible: scan guards (``record_variable_contexts``,
    # ``normalize_variable_tokens``, ``_unfilled_json_path_candidates``, replay
    # accumulators) and readers (``attach_variable_summaries``,
    # ``worker.tasks.metrics.signals``) check the flag directly. Changing
    # bindings resets ``type_checked_at`` for ``_type_backfill_candidates``.
    if "bindings" in update_data and list(update_data["bindings"] or []) != list(
        var.bindings or []
    ):
        var.type_checked_at = None
    for key, value in update_data.items():
        setattr(var, key, value)
    await session.commit()
    await session.refresh(var)
    await reindex_project_branch(session, project_id=project_id, branch_id=branch_id, slug=slug)
    return var, previous_name


async def delete_variable(
    session: AsyncSession,
    slug: str,
    variable_id: uuid.UUID,
    branch_id: uuid.UUID | None = None,
) -> str:
    """Delete one branch-scoped variable and return the name it had.

    Returning the name lets the caller write its audit record without a second
    lookup — the indexed (id, project_id, branch_id) read below is the only one
    the delete path needs.
    """
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    var = await _get_variable_in_branch(session, project_id, branch_id, variable_id)
    name = var.name
    await session.delete(var)
    await session.commit()
    await reindex_project_branch(session, project_id=project_id, branch_id=branch_id, slug=slug)
    return name


async def clear_variable_values(
    session: AsyncSession,
    slug: str,
    variable_id: uuid.UUID,
    branch_id: uuid.UUID | None = None,
    context_id: uuid.UUID | None = None,
) -> tuple[str, int]:
    """Delete observed ``VariableValue`` contexts and return ``(name, removed)``.

    Keeps metadata, overrides, and drift verdicts, then reindexes. Contexts
    repopulate only where a field value still names ``${token}``; clearing drops
    ``KeptReason.OBSERVED``, so an unreferenced scan variable can become retirable.
    """
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    var = await _get_variable_in_branch(session, project_id, branch_id, variable_id)
    name = var.name
    stmt = delete(VariableValue).where(
        VariableValue.project_id == project_id,
        VariableValue.branch_id == branch_id,
        VariableValue.variable_id == variable_id,
    )
    if context_id is not None:
        stmt = stmt.where(VariableValue.id == context_id)
    result = await session.execute(stmt)
    # ``Result`` only declares ``rowcount`` on the cursor subclass; the same
    # getattr the detection reset uses, for the same reason.
    removed = int(getattr(result, "rowcount", 0) or 0)
    await session.commit()
    # The event search document folds each context's source_column, value_kind,
    # observed_count and values into its body, so a clear that skipped this
    # would leave deleted values searchable.
    await reindex_project_branch(session, project_id=project_id, branch_id=branch_id, slug=slug)
    return name, removed


async def _load_variables_by_ids(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
    variable_ids: list[uuid.UUID],
) -> list[Variable]:
    result = await session.execute(
        select(Variable).where(
            Variable.project_id == project_id,
            Variable.branch_id == branch_id,
            Variable.id.in_(variable_ids),
        )
    )
    variables = list(result.scalars().all())
    missing = set(variable_ids) - {variable.id for variable in variables}
    if missing:
        raise HTTPException(status_code=404, detail="Property not found")
    return variables


async def bulk_update_variables(
    session: AsyncSession,
    slug: str,
    data: VariableBulkUpdate,
    branch_id: uuid.UUID | None = None,
) -> None:
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    variables = await _load_variables_by_ids(session, project_id, branch_id, data.variable_ids)
    if data.variable_type is not None:
        # All or nothing: a bulk type change never leaves some rows retyped and
        # the rest refused, and never drops a schema a person wrote.
        mismatched = []
        for variable in variables:
            try:
                check_schema_matches_type(data.variable_type, variable.json_schema)
            except PropertySchemaError:
                mismatched.append(variable.name)
        if mismatched:
            raise HTTPException(
                status_code=422,
                detail=f"variable_type {data.variable_type.value} does not match the json_schema"
                f" of: {', '.join(sorted(mismatched))}. Change or clear their schemas first.",
            )
    for variable in variables:
        if data.variable_type is not None:
            variable.variable_type = data.variable_type
        if data.description is not None:
            variable.description = data.description
        if data.allowed_values_add or data.allowed_values_remove:
            values = list(variable.allowed_values or [])
            if data.allowed_values_remove:
                removed = set(data.allowed_values_remove)
                values = [value for value in values if value not in removed]
            if data.allowed_values_add:
                values = merge_allowed_values(values, data.allowed_values_add)
            variable.allowed_values = values
    await session.commit()
    await reindex_project_branch(session, project_id=project_id, branch_id=branch_id, slug=slug)


async def bulk_delete_variables(
    session: AsyncSession,
    slug: str,
    data: VariableBulkDelete,
    branch_id: uuid.UUID | None = None,
) -> list[tuple[uuid.UUID, str]]:
    """Delete the named branch variables and return ``(id, name)`` pairs for audit.

    ``_load_variables_by_ids`` raises 404 if any requested id is missing from
    this branch.
    """
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    variables = await _load_variables_by_ids(session, project_id, branch_id, data.variable_ids)
    deleted = [(variable.id, variable.name) for variable in variables]
    for variable in variables:
        await session.delete(variable)
    await session.commit()
    await reindex_project_branch(session, project_id=project_id, branch_id=branch_id, slug=slug)
    return deleted


async def _get_variable_in_branch(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
    variable_id: uuid.UUID,
) -> Variable:
    result = await session.execute(
        select(Variable).where(
            Variable.id == variable_id,
            Variable.project_id == project_id,
            Variable.branch_id == branch_id,
        )
    )
    var = result.scalar_one_or_none()
    if not var:
        raise HTTPException(status_code=404, detail="Property not found")
    return var


async def list_event_overrides(
    session: AsyncSession,
    slug: str,
    variable_id: uuid.UUID,
    branch_id: uuid.UUID | None = None,
) -> list[VariableEventValueOverride]:
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    await _get_variable_in_branch(session, project_id, branch_id, variable_id)
    result = await session.execute(
        select(VariableEventValueOverride)
        .where(
            VariableEventValueOverride.project_id == project_id,
            VariableEventValueOverride.branch_id == branch_id,
            VariableEventValueOverride.variable_id == variable_id,
        )
        .order_by(VariableEventValueOverride.created_at)
    )
    return list(result.scalars().all())


async def upsert_event_override(
    session: AsyncSession,
    slug: str,
    variable_id: uuid.UUID,
    event_id: uuid.UUID,
    data: VariableEventOverrideUpsert,
    branch_id: uuid.UUID | None = None,
) -> tuple[VariableEventValueOverride, str]:
    """Upsert one per-event override and return ``(override, variable.name)``.

    Returns the variable name so the router's audit row (``target_type="variable"``)
    names the overridden variable rather than the event.
    """
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    variable = await _get_variable_in_branch(session, project_id, branch_id, variable_id)
    event = await session.execute(
        select(Event).where(
            Event.id == event_id,
            Event.project_id == project_id,
            Event.branch_id == branch_id,
        )
    )
    if not event.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="Event not found")
    existing = await session.execute(
        select(VariableEventValueOverride).where(
            VariableEventValueOverride.variable_id == variable_id,
            VariableEventValueOverride.event_id == event_id,
        )
    )
    override = existing.scalar_one_or_none()
    patch = data.model_dump(exclude_unset=True)
    if override is None:
        override = VariableEventValueOverride(
            project_id=project_id,
            branch_id=branch_id,
            variable_id=variable_id,
            event_id=event_id,
            values=None,
            required=False,
        )
        session.add(override)
    if "values" in patch:
        override.values = copy_override_values(patch["values"])
    if "required" in patch:
        override.required = patch["required"]
    await session.commit()
    await session.refresh(override)
    return override, variable.name


async def delete_event_override(
    session: AsyncSession,
    slug: str,
    variable_id: uuid.UUID,
    event_id: uuid.UUID,
    branch_id: uuid.UUID | None = None,
) -> tuple[str, str]:
    """Delete one per-event override and return ``(variable_name, event_name)``.

    Reads both names before deletion because the expired row's ``event``
    relationship cannot be loaded after commit on an async session.
    """
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    variable = await _get_variable_in_branch(session, project_id, branch_id, variable_id)
    result = await session.execute(
        select(VariableEventValueOverride).where(
            VariableEventValueOverride.variable_id == variable_id,
            VariableEventValueOverride.event_id == event_id,
        )
    )
    override = result.scalar_one_or_none()
    if not override:
        raise HTTPException(status_code=404, detail="Override not found")
    names = (variable.name, override.event_name)
    await session.delete(override)
    await session.commit()
    return names


async def list_event_properties(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    branch_id: uuid.UUID | None = None,
) -> list[EventPropertyResponse]:
    """The event's property list: every variable with an entry for it, by name."""
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    found = (
        await session.execute(
            select(Event.id, Event.required_presence_threshold).where(
                Event.id == event_id,
                Event.project_id == project_id,
                Event.branch_id == branch_id,
            )
        )
    ).first()
    if found is None:
        raise HTTPException(status_code=404, detail="Event not found")
    threshold = effective_threshold(found.required_presence_threshold)
    rows = (
        await session.execute(
            select(VariableEventValueOverride, Variable)
            .join(Variable, Variable.id == VariableEventValueOverride.variable_id)
            .where(
                VariableEventValueOverride.branch_id == branch_id,
                VariableEventValueOverride.event_id == event_id,
            )
            .order_by(Variable.name)
        )
    ).all()
    presence: dict[uuid.UUID, float] = {}
    for variable_id, rate in await session.execute(
        select(VariableValue.variable_id, func.max(VariableValue.presence_rate))
        .where(
            VariableValue.branch_id == branch_id,
            VariableValue.event_id == event_id,
            VariableValue.presence_rate.is_not(None),
        )
        .group_by(VariableValue.variable_id)
    ):
        # MAX over rows filtered to a non-NULL ``presence_rate`` is never NULL.
        assert rate is not None
        presence[variable_id] = rate
    return [
        EventPropertyResponse(
            id=entry.id,
            variable_id=variable.id,
            name=variable.name,
            variable_type=variable.variable_type,
            json_schema=variable.json_schema,
            description=variable.description,
            required=entry.required,
            values=copy_override_values(entry.values),
            effective_values=list(
                entry.values if entry.values is not None else variable.allowed_values or []
            ),
            presence_rate=presence.get(variable.id),
            suggested_required=(
                None if variable.id not in presence else presence[variable.id] >= threshold
            ),
        )
        for entry, variable in rows
    ]
