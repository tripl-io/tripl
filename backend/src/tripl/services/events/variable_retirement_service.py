"""Operator-triggered retirement of unused scan-minted variables.

Uses the predicate in :mod:`tripl.core.variable_retirement` (shared with
``worker.variable_sweep``). Runs bulk statements with
``synchronize_session=False``, commits, and is idempotent on repeat calls.

``dry_run=True`` is the default so operators review ``kept_*`` reason counts
before deleting or excluding rows.
"""

from __future__ import annotations

import uuid

from sqlalchemy import Select, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from tripl.core.id_chunks import chunked
from tripl.core.variable_retirement import RetirementPlan, plan_retirement, referenced_tokens
from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_meta_value import EventMetaValue
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.models.variable_value import VariableValue
from tripl.models.variable_value_drift import VariableValueDrift
from tripl.services.plan.plan_branch_lookup import resolve_branch_id
from tripl.services.search.search_service import reindex_project_branch

# Batch size for ``IN (...)`` mutations over an unbounded variable set. Must stay
# below asyncpg's limit of 32767 bind parameters. Keep in sync with
# ``worker.variable_sweep._DELETE_BATCH``.
_DELETE_BATCH = 1000


async def _variable_ids_with_rows(
    session: AsyncSession,
    column: InstrumentedAttribute[uuid.UUID],
    scoped_variable_ids: Select[uuid.UUID],
) -> set[uuid.UUID]:
    """Return which branch variables have at least one row on ``column``.

    Takes ``scoped_variable_ids`` as a subquery, not an id list: the set is
    unbounded, and a literal list could exceed asyncpg's limit of 32767 bind
    parameters.
    """
    rows = await session.execute(select(column).where(column.in_(scoped_variable_ids)).distinct())
    return set(rows.scalars().all())


async def plan_project_retirement(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
) -> RetirementPlan:
    """Compute the retirement plan for one project branch without writing.

    Scans field and meta values in two project-scoped queries rather than
    issuing one ``LIKE`` query per variable.
    """
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    scope = (Variable.project_id == project_id, Variable.branch_id == branch_id)
    variables = list((await session.execute(select(Variable).where(*scope))).scalars().all())
    if not variables:
        return RetirementPlan()

    # Read BOTH field values and meta values: ``${token}`` is valid in both,
    # but ``VariableValue`` contexts are keyed by ``field_definition_id`` and
    # cover field values only. Skipping meta values would retire variables
    # referenced only there and trigger "Unknown property token" warnings in
    # ``event_service._attach_template_warnings``.
    field_values = (
        (
            await session.execute(
                select(EventFieldValue.value)
                .join(Event, EventFieldValue.event_id == Event.id)
                .where(Event.project_id == project_id, Event.branch_id == branch_id)
            )
        )
        .scalars()
        .all()
    )
    meta_values = (
        (
            await session.execute(
                select(EventMetaValue.value)
                .join(Event, EventMetaValue.event_id == Event.id)
                .where(Event.project_id == project_id, Event.branch_id == branch_id)
            )
        )
        .scalars()
        .all()
    )
    values = [*field_values, *meta_values]

    scoped_ids = select(Variable.id).where(*scope)
    return plan_retirement(
        variables,
        referenced=referenced_tokens(values),
        with_contexts=await _variable_ids_with_rows(session, VariableValue.variable_id, scoped_ids),
        with_drifts=await _variable_ids_with_rows(
            session, VariableValueDrift.variable_id, scoped_ids
        ),
        with_overrides=await _variable_ids_with_rows(
            session, VariableEventValueOverride.variable_id, scoped_ids
        ),
    )


async def retire_unused_variables(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
    slug: str,
    mode: str = "delete",
    dry_run: bool = True,
) -> dict[str, int]:
    """Apply or preview the retirement plan; commits and reindexes only when acting.

    ``mode="delete"`` removes rows. ``mode="exclude"`` marks
    ``excluded_from_scans=True`` as a tombstone so a binding still present in
    the warehouse is not recreated on the next scan.
    """
    plan = await plan_project_retirement(session, project_id=project_id, branch_id=branch_id)
    counts = {"scanned": plan.scanned, "retirable": len(plan.retirable), "retired": 0}
    counts.update({f"kept_{reason}": count for reason, count in plan.kept.items()})
    if dry_run or not plan.retirable:
        return counts

    for batch in chunked(plan.retirable, _DELETE_BATCH):
        statement = (
            update(Variable).where(Variable.id.in_(batch)).values(excluded_from_scans=True)
            if mode == "exclude"
            else delete(Variable).where(Variable.id.in_(batch))
        )
        await session.execute(statement.execution_options(synchronize_session=False))

    counts["retired"] = len(plan.retirable)
    await session.commit()
    resolved_branch_id = await resolve_branch_id(session, project_id, branch_id)
    await reindex_project_branch(
        session, project_id=project_id, branch_id=resolved_branch_id, slug=slug
    )
    return counts
