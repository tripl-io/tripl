"""Detect observed variable values outside documented allowed-value lists.

Runs inside ``generate_events`` after variable contexts are saved, upserting
``VariableValueDrift`` rows keyed on ``(variable_id, event_id)``.

``accepted`` rows freeze so new novel values cannot be silently absorbed: a scan
reopens the row if any novel value falls outside ``observed_values`` intersected
with the documented values (per-event override union global ``allowed_values``,
so a global accept on an overridden pair stays resolved, while manually removed
values resurface). ``snoozed`` and ``false_positive`` rows refresh in place and
are never reopened by a scan.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Context, Decimal, InvalidOperation
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from tripl.core.analyzers._event_generator_variables import PendingVariableContexts
from tripl.core.bulk_rows import Excluded, upsert
from tripl.models.schema_drift import SCHEMA_DRIFT_STATUS_ACCEPTED, SCHEMA_DRIFT_STATUS_OPEN
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.models.variable_value_drift import VariableValueDrift

NOVEL_VALUE_SAMPLE_LIMIT = 20

_TRUE_SPELLINGS = frozenset({"true", "t", "1", "yes"})
_FALSE_SPELLINGS = frozenset({"false", "f", "0", "no"})
#: A number whose decimal exponent is further out than this keeps its spelling:
#: written out plainly, ``1e999999`` is a million digits.
_MAX_PLAIN_EXPONENT = 100


def canonical_value(value: str, kind: str | None) -> str:
    """Canonicalize ``value`` for ``number`` or ``boolean`` drift comparison.

    Maps warehouse spellings (``True``, ``10.00``) to documented forms (``true``,
    ``10``). Unparseable values and exponents beyond :data:`_MAX_PLAIN_EXPONENT`
    return unchanged so they remain detectable as novel.
    """
    if kind == "boolean":
        folded = value.strip().lower()
        if folded in _TRUE_SPELLINGS:
            return "true"
        if folded in _FALSE_SPELLINGS:
            return "false"
        return value
    if kind == "number":
        try:
            number = Decimal(value.strip())
        except InvalidOperation:
            return value
        if not number.is_finite():
            return value
        if number.is_zero():
            return "0"
        if abs(number.adjusted()) > _MAX_PLAIN_EXPONENT:
            return value
        # ``normalize`` drops trailing zeros (``10.00`` becomes ``10``) and ``f``
        # avoids exponent notation; precision matches digit length to avoid rounding ids.
        exact = Context(prec=max(1, len(number.as_tuple().digits)))
        try:
            return format(number.normalize(exact), "f")
        except ArithmeticError:  # a decimal signal the context traps
            return value
    return value


def _accepted_sets_by_pair(
    session: Session,
    *,
    project_id: uuid.UUID,
    variable_ids: set[uuid.UUID],
    event_ids: set[uuid.UUID],
) -> dict[tuple[uuid.UUID, uuid.UUID], tuple[uuid.UUID, set[str]]]:
    """Row id + accepted value set for every accepted pair in scope.

    Selected as columns rather than ORM entities so the later bulk upsert,
    which bypasses the identity map, cannot be shadowed by stale instances.
    """
    return {
        (variable_id, event_id): (drift_id, set(observed or []))
        for drift_id, variable_id, event_id, observed in session.execute(
            select(
                VariableValueDrift.id,
                VariableValueDrift.variable_id,
                VariableValueDrift.event_id,
                VariableValueDrift.observed_values,
            ).where(
                VariableValueDrift.project_id == project_id,
                VariableValueDrift.variable_id.in_(variable_ids),
                VariableValueDrift.event_id.in_(event_ids),
                VariableValueDrift.status == SCHEMA_DRIFT_STATUS_ACCEPTED,
            )
        ).all()
    }


def detect_variable_value_drifts(
    session: Session,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
    scan_config_id: uuid.UUID | None,
    contexts: PendingVariableContexts,
) -> int:
    """Upsert drift rows for observed values missing from documented lists.

    Uses per-event override when set, else global ``allowed_values`` (empty means
    unconstrained). Returns written ``(variable, event)`` pair count, skipping
    pairs fully covered by an existing acceptance.
    """
    if not contexts:
        return 0

    variable_ids = {variable_id for variable_id, _, _ in contexts}
    event_ids = {event_id for _, event_id, _ in contexts}

    variables_by_id: dict[uuid.UUID, Variable] = {
        variable.id: variable
        for variable in session.execute(
            select(Variable).where(Variable.id.in_(variable_ids))
        ).scalars()
    }
    override_query = select(VariableEventValueOverride).where(
        VariableEventValueOverride.project_id == project_id,
        VariableEventValueOverride.variable_id.in_(variable_ids),
        VariableEventValueOverride.event_id.in_(event_ids),
    )
    if branch_id is not None:
        override_query = override_query.where(VariableEventValueOverride.branch_id == branch_id)
    overrides: dict[tuple[uuid.UUID, uuid.UUID], list[str]] = {
        (override.variable_id, override.event_id): list(override.values)
        for override in session.execute(override_query).scalars()
        # A property entry without an override leaves the global list in force.
        if override.values is not None
    }

    novel_by_pair: dict[tuple[uuid.UUID, uuid.UUID], list[str]] = {}
    resolved_by_pair: dict[tuple[uuid.UUID, uuid.UUID], set[str]] = {}
    kind_by_pair: dict[tuple[uuid.UUID, uuid.UUID], str] = {}
    for (variable_id, event_id, _), context in contexts.items():
        variable = variables_by_id.get(variable_id)
        if variable is None:
            continue
        documented = overrides.get((variable_id, event_id), list(variable.allowed_values or []))
        if not documented:
            continue
        # Only an authored-token context names a kind; the planner's contexts
        # are compared as text.
        kind = context.canonical_kind
        if kind is not None:
            kind_by_pair.setdefault((variable_id, event_id), kind)
        documented_set = {canonical_value(value, kind) for value in documented}
        # What an acceptance can be trusted to have resolved: the pair's own
        # documented list, plus the variable's global list. The union covers the
        # one case where they differ — accepting globally on a pair that has an
        # override writes to ``allowed_values`` while the override still governs
        # what counts as novel.
        resolved_by_pair[(variable_id, event_id)] = documented_set | {
            canonical_value(value, kind) for value in variable.allowed_values or []
        }
        novel = novel_by_pair.setdefault((variable_id, event_id), [])
        for raw in context.values:
            value = canonical_value(raw, kind)
            if value not in documented_set and value not in novel:
                novel.append(value)

    accepted_by_pair = _accepted_sets_by_pair(
        session,
        project_id=project_id,
        variable_ids=variable_ids,
        event_ids=event_ids,
    )

    rows: list[dict[str, Any]] = []
    reopen_ids: list[uuid.UUID] = []
    now = datetime.now(UTC)
    for (variable_id, event_id), novel in novel_by_pair.items():
        if not novel:
            continue
        accepted = accepted_by_pair.get((variable_id, event_id))
        if accepted is not None:
            drift_id, accepted_values = accepted
            # Intersect stored accepted values with documented values so any
            # undocumented or later-removed value reopens the drift row.
            pair_kind = kind_by_pair.get((variable_id, event_id))
            accepted_values = {
                canonical_value(value, pair_kind) for value in accepted_values
            } & resolved_by_pair.get((variable_id, event_id), set())
            if set(novel) <= accepted_values:
                # Still inside the resolved set: leave the row untouched so its
                # evidence (and its retention clock) stay frozen at acceptance.
                continue
            reopen_ids.append(drift_id)
        rows.append(
            {
                "id": uuid.uuid4(),
                "project_id": project_id,
                "variable_id": variable_id,
                "event_id": event_id,
                "scan_config_id": scan_config_id,
                "observed_values": novel[:NOVEL_VALUE_SAMPLE_LIMIT],
                "detected_at": now,
            }
        )
    if not rows:
        return 0

    def _refresh(excluded: Excluded) -> dict[str, Any]:
        # The incoming ``scan_config_id`` wins: detection and dispatch run in the
        # same task for the same config, and the alert query filters on this
        # column. COALESCE so a caller without a config cannot blank it.
        return {
            "observed_values": excluded["observed_values"],
            "detected_at": excluded["detected_at"],
            "scan_config_id": func.coalesce(
                excluded["scan_config_id"], VariableValueDrift.scan_config_id
            ),
        }

    upsert(session, VariableValueDrift, rows, keys=["variable_id", "event_id"], update=_refresh)

    if reopen_ids:
        # The upsert just replaced the evidence with values the acceptance does
        # not cover; drop the resolution (note included — it described the
        # accepted set) so review and alerting pick the row up again.
        session.execute(
            update(VariableValueDrift)
            .where(VariableValueDrift.id.in_(reopen_ids))
            .values(
                status=SCHEMA_DRIFT_STATUS_OPEN,
                resolution_note=None,
                resolved_at=None,
                resolved_by=None,
                snoozed_until=None,
            )
        )
    return len(rows)
