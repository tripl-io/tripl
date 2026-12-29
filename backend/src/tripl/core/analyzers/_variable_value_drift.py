"""Detect observed variable values outside documented allowed-value lists.

Runs inside ``generate_events`` after variable contexts are saved, upserting
``VariableValueDrift`` rows keyed on ``(variable_id, event_id)``. Each scan stores the
values it saw in ``variable_value_drift_scans``; the drift row joins them.

``accepted`` rows freeze so new novel values cannot be silently absorbed: a scan
reopens the row if any novel value falls outside ``observed_values`` intersected
with the documented values (per-event override union global ``allowed_values``,
so a global accept on an overridden pair stays resolved, while manually removed
values resurface). ``snoozed`` and ``false_positive`` rows refresh in place and
are never reopened by a scan.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Mapping
from datetime import UTC, datetime
from decimal import Context, Decimal, InvalidOperation
from typing import Any

from sqlalchemy import delete, select, tuple_, update
from sqlalchemy.orm import Session

from tripl.core.analyzers._event_generator_variables import PendingVariableContexts
from tripl.core.bulk_rows import upsert
from tripl.core.drift_activity import retention_cutoff
from tripl.core.drift_ownership import (
    VALUE_DRIFT_SCANS,
    ValueSighting,
    joined_values,
    load_value_sightings,
    merge_observed_values,
    record_drift_owners,
    rest_drift_on,
)
from tripl.core.id_chunks import chunked
from tripl.models.schema_drift import SCHEMA_DRIFT_STATUS_ACCEPTED, SCHEMA_DRIFT_STATUS_OPEN
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.models.variable_value_drift import VariableValueDrift, VariableValueDriftScan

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


def _settle_sightings(
    session: Session,
    drift_id: uuid.UUID,
    sightings: Iterable[ValueSighting],
    *,
    documented: Collection[str],
    kind: str | None,
) -> list[ValueSighting]:
    """Drop documented values from ``sightings``, and scans left with none as owners.

    Returns what is left, in the order given.
    """
    left: list[ValueSighting] = []
    for sighting in sightings:
        values = [
            value
            for value in sighting.observed_values
            if canonical_value(value, kind) not in documented
        ]
        row = (
            VariableValueDriftScan.variable_value_drift_id == drift_id,
            VariableValueDriftScan.scan_config_id == sighting.scan_config_id,
        )
        if not values:
            session.execute(delete(VariableValueDriftScan).where(*row))
            continue
        if values != sighting.observed_values:
            session.execute(
                update(VariableValueDriftScan).where(*row).values(observed_values=values)
            )
        left.append(sighting._replace(observed_values=values))
    return left


def _clear_documented_drifts(
    session: Session,
    *,
    project_id: uuid.UUID,
    contracts: Mapping[tuple[uuid.UUID, uuid.UUID], tuple[list[str], str | None]],
) -> None:
    """Drop values documented since from untriaged open rows, and rows left with none.

    Every owning scan's stored values are judged, so a row stays while another scan
    has an undocumented one. ``contracts`` maps a pair to its documented list and
    comparison kind; an empty list is no contract. A value missing from this run is no
    evidence: a run reads one window, and a deleted row comes back as a new incident
    past its cooldown.
    """
    if not contracts:
        return
    rows = session.execute(
        select(
            VariableValueDrift.id,
            VariableValueDrift.variable_id,
            VariableValueDrift.event_id,
            VariableValueDrift.observed_values,
        ).where(
            VariableValueDrift.project_id == project_id,
            VariableValueDrift.variable_id.in_({variable_id for variable_id, _ in contracts}),
            VariableValueDrift.event_id.in_({event_id for _, event_id in contracts}),
            VariableValueDrift.status == SCHEMA_DRIFT_STATUS_OPEN,
            VariableValueDrift.resolution_note.is_(None),
        )
    ).all()
    sightings_by_drift = load_value_sightings(session, [row.id for row in rows])
    settled_ids: list[uuid.UUID] = []
    for row_id, variable_id, event_id, observed in rows:
        contract = contracts.get((variable_id, event_id))
        if contract is None:
            continue
        own_list, kind = contract
        documented = {canonical_value(value, kind) for value in own_list}
        sightings = sightings_by_drift.get(row_id, [])
        if not own_list:
            settled_ids.append(row_id)
        elif not sightings:
            # No scan owns the row, so its own values are all the evidence there is.
            if all(canonical_value(value, kind) in documented for value in observed or []):
                settled_ids.append(row_id)
        elif all(
            canonical_value(value, kind) in documented
            for sighting in sightings
            for value in sighting.observed_values
        ):
            settled_ids.append(row_id)
        else:
            left = _settle_sightings(session, row_id, sightings, documented=documented, kind=kind)
            if left != sightings:
                rest_drift_on(session, row_id, left)
    for batch in chunked(settled_ids):
        session.execute(delete(VariableValueDrift).where(VariableValueDrift.id.in_(batch)))


def _record_sightings(
    session: Session,
    *,
    project_id: uuid.UUID,
    scan_config_id: uuid.UUID | None,
    novel_by_pair: Mapping[tuple[uuid.UUID, uuid.UUID], list[str]],
    documented_by_pair: Mapping[tuple[uuid.UUID, uuid.UUID], tuple[Collection[str], str | None]],
    now: datetime,
) -> None:
    """Store this scan's values as its own and join every current scan's on the drift row.

    Call after the upsert of the drift rows: a concurrent scan inserting the same pair
    keeps its own id, so the ids are read back rather than taken from the insert.
    """
    drift_ids: dict[uuid.UUID, tuple[uuid.UUID, uuid.UUID]] = {}
    for batch in chunked(list(novel_by_pair), 500):
        for drift_id, variable_id, event_id in session.execute(
            select(
                VariableValueDrift.id, VariableValueDrift.variable_id, VariableValueDrift.event_id
            ).where(
                VariableValueDrift.project_id == project_id,
                tuple_(VariableValueDrift.variable_id, VariableValueDrift.event_id).in_(batch),
            )
        ).all():
            drift_ids[drift_id] = (variable_id, event_id)
    record_drift_owners(
        session,
        VALUE_DRIFT_SCANS,
        drift_ids=drift_ids,
        scan_config_id=scan_config_id,
        seen_at=now,
        observed_values={drift_id: novel_by_pair[pair] for drift_id, pair in drift_ids.items()},
    )
    cutoff = retention_cutoff(now)
    for drift_id, sightings in load_value_sightings(session, list(drift_ids)).items():
        pair = drift_ids[drift_id]
        documented, kind = documented_by_pair[pair]
        others = _settle_sightings(
            session,
            drift_id,
            [sighting for sighting in sightings if sighting.scan_config_id != scan_config_id],
            documented=documented,
            kind=kind,
        )
        joined = merge_observed_values(novel_by_pair[pair], joined_values(others, cutoff))
        if joined != novel_by_pair[pair]:
            session.execute(
                update(VariableValueDrift)
                .where(VariableValueDrift.id == drift_id)
                .values(observed_values=joined)
            )


def detect_variable_value_drifts(
    session: Session,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
    scan_config_id: uuid.UUID | None,
    contexts: PendingVariableContexts,
) -> int:
    """Upsert drift rows for observed values missing from documented lists.

    Per-event overrides are enforced only on per-event observations
    (``ContextFacts.per_event``). Column- and config-wide samples mix the values of
    every event, so they check against the global ``allowed_values`` plus what any
    event of the variable documents. Clears untriaged open rows whose values have
    been documented since.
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
    )
    if branch_id is not None:
        override_query = override_query.where(VariableEventValueOverride.branch_id == branch_id)
    overrides: dict[tuple[uuid.UUID, uuid.UUID], list[str]] = {
        (override.variable_id, override.event_id): list(override.values)
        for override in session.execute(override_query).scalars()
        # A property entry without an override leaves the global list in force.
        if override.values is not None
    }

    # Every event's list, not only this run's: a column sample can hold a value of
    # an event the run did not see.
    documented_by_event: dict[uuid.UUID, list[str]] = {}
    for (variable_id, _), values in overrides.items():
        documented_by_event.setdefault(variable_id, []).extend(values)

    novel_by_pair: dict[tuple[uuid.UUID, uuid.UUID], list[str]] = {}
    resolved_by_pair: dict[tuple[uuid.UUID, uuid.UUID], set[str]] = {}
    kind_by_pair: dict[tuple[uuid.UUID, uuid.UUID], str] = {}
    contracts: dict[tuple[uuid.UUID, uuid.UUID], tuple[list[str], str | None]] = {}
    for (variable_id, event_id, _), context in contexts.items():
        variable = variables_by_id.get(variable_id)
        if variable is None:
            continue
        pair = (variable_id, event_id)
        global_allowed = list(variable.allowed_values or [])
        own_list = overrides.get(pair, global_allowed)
        if pair not in contracts or context.canonical_kind is not None:
            contracts[pair] = (own_list, context.canonical_kind)
        if not own_list or not (context.per_event or global_allowed):
            continue
        documented = (
            own_list
            if context.per_event
            else [*global_allowed, *documented_by_event.get(variable_id, [])]
        )
        # Only an authored-token context names a kind; the planner's contexts
        # are compared as text.
        kind = context.canonical_kind
        if kind is not None:
            kind_by_pair.setdefault(pair, kind)
        documented_set = {canonical_value(value, kind) for value in documented}
        # What an acceptance can be trusted to have resolved: the pair's own
        # documented list, plus the variable's global list. The union covers the
        # one case where they differ — accepting globally on a pair that has an
        # override writes to ``allowed_values`` while the override still governs
        # what counts as novel.
        resolved_by_pair[pair] = documented_set | {
            canonical_value(value, kind) for value in global_allowed
        }
        novel = novel_by_pair.setdefault(pair, [])
        for raw in context.values:
            value = canonical_value(raw, kind)
            if value not in documented_set and value not in novel:
                novel.append(value)

    still_drifting = {pair for pair, novel in novel_by_pair.items() if novel}
    _clear_documented_drifts(
        session,
        project_id=project_id,
        contracts={pair: own for pair, own in contracts.items() if pair not in still_drifting},
    )

    accepted_by_pair = _accepted_sets_by_pair(
        session,
        project_id=project_id,
        variable_ids=variable_ids,
        event_ids=event_ids,
    )

    rows: list[dict[str, Any]] = []
    reopen_ids: list[uuid.UUID] = []
    # What clears another scan's stored values on a row this run writes.
    documented_by_pair: dict[tuple[uuid.UUID, uuid.UUID], tuple[Collection[str], str | None]] = {}
    now = datetime.now(UTC)
    for (variable_id, event_id), novel in novel_by_pair.items():
        if not novel:
            continue
        own_list, contract_kind = contracts[(variable_id, event_id)]
        documented_by_pair[(variable_id, event_id)] = (
            {canonical_value(value, contract_kind) for value in own_list},
            contract_kind,
        )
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
            # A value the acceptance settled stays settled for every scan.
            documented_by_pair[(variable_id, event_id)] = (
                resolved_by_pair[(variable_id, event_id)],
                pair_kind,
            )
        rows.append(
            {
                "id": uuid.uuid4(),
                "project_id": project_id,
                "variable_id": variable_id,
                "event_id": event_id,
                "observed_values": novel[:NOVEL_VALUE_SAMPLE_LIMIT],
                "detected_at": now,
            }
        )
    if not rows:
        return 0

    upsert(
        session,
        VariableValueDrift,
        rows,
        keys=["variable_id", "event_id"],
        update=["observed_values", "detected_at"],
    )

    _record_sightings(
        session,
        project_id=project_id,
        scan_config_id=scan_config_id,
        novel_by_pair={
            (row["variable_id"], row["event_id"]): row["observed_values"] for row in rows
        },
        documented_by_pair=documented_by_pair,
        now=now,
    )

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
