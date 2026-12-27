"""Shared active and retention predicates for schema, value, and property drift rows.

Used by drift lists, badges, health scores, open signals, alert dispatch, replays,
digests, and retention sweeps (async or sync). Callers add their own scope.

- Active (:func:`active_drift_clauses`): ``open``, or ``snoozed`` with expired snooze.
- Retention (:func:`retention_cutoff`): a row whose ``detected_at`` is older than
  :data:`DRIFT_RETENTION_DAYS` is out of view. Writers refresh ``detected_at`` while the
  drift is still observed, so only a drift that stopped ages out. Replays and digests apply
  their own window.
- ``services.alerting.alerting_scope_readiness`` uses statuses and retention without
  snooze expiry to check whether a scope can fire at all.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Final

from sqlalchemy.sql.elements import ColumnElement

from tripl.models.property_drift import PropertyDrift
from tripl.models.schema_drift import (
    SCHEMA_DRIFT_STATUS_OPEN,
    SCHEMA_DRIFT_STATUS_SNOOZED,
    SchemaDrift,
)
from tripl.models.variable_value_drift import VariableValueDrift

#: Days a drift row stays in view after it was last detected.
DRIFT_RETENTION_DAYS: Final = 30

#: The statuses a drift can be active in. ``accepted`` and ``false_positive``
#: are decisions, kept only for history.
ACTIVE_DRIFT_STATUSES: Final = (SCHEMA_DRIFT_STATUS_OPEN, SCHEMA_DRIFT_STATUS_SNOOZED)

type DriftModel = type[SchemaDrift] | type[VariableValueDrift] | type[PropertyDrift]


def retention_cutoff(now: datetime | None = None) -> datetime:
    """The oldest ``detected_at`` still in view at ``now`` (default: the current time)."""
    return (now or datetime.now(UTC)) - timedelta(days=DRIFT_RETENTION_DAYS)


def active_drift_clauses(model: DriftModel, now: datetime) -> list[ColumnElement[bool]]:
    """Open, or snoozed until an instant at or before ``now``. Retention is not applied.

    A snoozed row with NULL ``snoozed_until`` counts as active.
    """
    return [
        model.status.in_(ACTIVE_DRIFT_STATUSES),
        (model.status != SCHEMA_DRIFT_STATUS_SNOOZED)
        | (model.snoozed_until.is_(None))
        | (model.snoozed_until <= now),
    ]
