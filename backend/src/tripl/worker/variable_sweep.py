"""Retire unreferenced scan-created variables at the end of a scan.

Shares the predicate in :mod:`tripl.core.variable_retirement` with
``variable_retirement_service`` using sync queries. Run it after the scan's commit, so a
later failure cannot undo it, and before the reindex, so search sees the retired set.

A narrow window can replace a scalar column's stored ``${token}`` with a literal,
so a live variable looks unused. The sweep is project-wide and cannot tell which
config rewrote a value. Scalar-derived variables are therefore judged only when
``include_scalar_derived`` is true and every project ``ScanConfig`` sets
``scan_lookback_hours``. JSON-derived variables are always judged.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import Select, delete, select
from sqlalchemy.orm import InstrumentedAttribute, Session

from tripl.core.id_chunks import chunked
from tripl.core.variable_retirement import is_json_derived, plan_retirement, referenced_tokens
from tripl.models.domain_enums import FieldDefinitionType
from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_meta_value import EventMetaValue
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.scan_config import ScanConfig
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.models.variable_value import VariableValue
from tripl.models.variable_value_drift import VariableValueDrift

logger = logging.getLogger(__name__)

# PostgreSQL allows at most 65535 bind parameters per statement, and the number of
# variables to delete has no upper bound. Keep the same value as
# ``variable_retirement_service._DELETE_BATCH``.
_DELETE_BATCH = 1000


def retired_details_line(count: int) -> str:
    """Format the shared scan-summary line used by ``collect_metrics`` and ``run_scan``."""
    return f"Retired {count} unused variables no event refers to"


def _ids_with_rows(
    session: Session,
    column: InstrumentedAttribute[uuid.UUID],
    scoped_variable_ids: Select[uuid.UUID],
) -> set[uuid.UUID]:
    """Return variable ids that have rows in ``column``.

    Uses a subquery rather than a literal ``IN`` list to stay below PostgreSQL's
    65535 bind-parameter limit. Mirrors ``variable_retirement_service._variable_ids_with_rows``.
    """
    return set(
        session.execute(select(column).where(column.in_(scoped_variable_ids)).distinct()).scalars()
    )


def _json_column_names(
    session: Session,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
) -> set[str]:
    """Return FieldDefinition names that are JSON-typed on every event type in the branch.

    A name that is ``json`` on one event type and scalar on another is treated as
    scalar so a narrow window cannot retire its variable. Reads stored field types
    rather than the warehouse; stale scalar types err safely toward deferring.
    """
    scope = [EventType.project_id == project_id]
    if branch_id is not None:
        scope.append(EventType.branch_id == branch_id)
    only_json: dict[str, bool] = {}
    for name, field_type in session.execute(
        select(FieldDefinition.name, FieldDefinition.field_type)
        .join(EventType, FieldDefinition.event_type_id == EventType.id)
        .where(*scope)
        .distinct()
    ):
        only_json[name] = only_json.get(name, True) and field_type == FieldDefinitionType.json
    return {name for name, is_json in only_json.items() if is_json}


def retire_unused_variables(
    session: Session,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
    include_scalar_derived: bool = True,
) -> int:
    """Delete unreferenced scan-created variables for a project branch.

    Defers scalar-derived variables if ``include_scalar_derived`` is false or any
    project ``ScanConfig``, not only the current one, leaves ``scan_lookback_hours``
    unset. Commits on delete. Returns rows actually deleted: a concurrent sweep may win some.
    """
    scope = [Variable.project_id == project_id]
    value_scope = [Event.project_id == project_id]
    if branch_id is not None:
        scope.append(Variable.branch_id == branch_id)
        value_scope.append(Event.branch_id == branch_id)

    # The contexts are answered by the anti-join below, never loaded here.
    variables = list(session.execute(select(Variable).where(*scope)).scalars())
    if not variables:
        return 0

    if include_scalar_derived:
        unbounded_config = session.execute(
            select(ScanConfig.id)
            .where(
                ScanConfig.project_id == project_id,
                ScanConfig.scan_lookback_hours.is_(None),
            )
            .limit(1)
        ).scalar_one_or_none()
        include_scalar_derived = unbounded_config is None

    deferred = 0
    if not include_scalar_derived:
        json_columns = _json_column_names(session, project_id=project_id, branch_id=branch_id)
        candidates = [v for v in variables if is_json_derived(v, json_columns)]
        deferred = len(variables) - len(candidates)
        variables = candidates
        if not variables:
            return 0

    # BOTH value tables — see the note in ``variable_retirement_service``. A
    # ``${token}`` is legal in an event's field values and in its META values,
    # and only the first produces a ``VariableValue`` context, so reading field
    # values alone would retire a variable referenced solely from a meta value.
    values = [
        *session.execute(
            select(EventFieldValue.value)
            .join(Event, EventFieldValue.event_id == Event.id)
            .where(*value_scope)
        ).scalars(),
        *session.execute(
            select(EventMetaValue.value)
            .join(Event, EventMetaValue.event_id == Event.id)
            .where(*value_scope)
        ).scalars(),
    ]

    scoped_ids = select(Variable.id).where(*scope)
    plan = plan_retirement(
        variables,
        referenced=referenced_tokens(values),
        with_contexts=_ids_with_rows(session, VariableValue.variable_id, scoped_ids),
        with_drifts=_ids_with_rows(session, VariableValueDrift.variable_id, scoped_ids),
        with_overrides=_ids_with_rows(session, VariableEventValueOverride.variable_id, scoped_ids),
    )
    if not plan.retirable:
        return 0

    # Batch deletes to stay under PostgreSQL's 65535 bind-parameter ceiling and
    # sum actual rowcounts so concurrent sweeps do not double-count.
    retired = 0
    for batch in chunked(plan.retirable, _DELETE_BATCH):
        result = session.execute(
            delete(Variable)
            .where(Variable.id.in_(batch))
            .execution_options(synchronize_session=False)
        )
        rowcount = getattr(result, "rowcount", 0)
        retired += int(rowcount or 0)
    session.commit()
    # Log whenever the plan is non-empty, even when retired is 0: retired below
    # planned identifies a concurrent sibling sweep, and deferred records skipped
    # scalar-derived variables.
    logger.info(
        "Retired unreferenced scan-created variables",
        extra={
            "project_id": str(project_id),
            "retired": retired,
            "planned": len(plan.retirable),
            "scanned": plan.scanned,
            "deferred": deferred,
        },
    )
    return retired
