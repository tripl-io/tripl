"""The triage state machine schema, value and property drift share."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import UTC, datetime
from typing import Any, Final

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core.drift_ownership import DriftScanTable, delete_orphaned_drifts_stmt
from tripl.models.domain_enums import SchemaDriftStatus
from tripl.models.property_drift import PropertyDrift
from tripl.models.schema_drift import SchemaDrift
from tripl.models.user import User
from tripl.models.variable_value_drift import VariableValueDrift
from tripl.schemas.drift_action import DriftAction, DriftActionRequest

_STATUS_AFTER: Final[dict[DriftAction, str]] = {
    "accept": SchemaDriftStatus.accepted.value,
    "snooze": SchemaDriftStatus.snoozed.value,
    "false_positive": SchemaDriftStatus.false_positive.value,
    "reopen": SchemaDriftStatus.open.value,
}


def apply_triage(
    drift: SchemaDrift | VariableValueDrift | PropertyDrift,
    data: DriftActionRequest,
    user: User,
) -> None:
    """Record one triage decision on a drift row; 422 for an unknown action.

    An ``accept`` changes the plan first and calls this after: that change can
    be refused, and a refused accept leaves the row as it was.
    """
    status = _STATUS_AFTER.get(data.action)
    if status is None:
        raise HTTPException(status_code=422, detail="Unsupported drift action")
    resolved = data.action in ("accept", "false_positive")
    drift.status = status
    drift.resolved_at = datetime.now(UTC) if resolved else None
    drift.resolved_by = None if data.action == "reopen" else user.id
    drift.snoozed_until = data.snoozed_until if data.action == "snooze" else None
    # An omitted note keeps the stored one and an explicit null clears it; only
    # ``model_fields_set`` tells the two apart.
    if data.action == "reopen":
        drift.resolution_note = None
    elif "note" in data.model_fields_set:
        drift.resolution_note = data.note


async def delete_orphaned_drifts(
    session: AsyncSession,
    table: DriftScanTable[Any, Any],
    scan_config_ids: Collection[uuid.UUID],
) -> int:
    """Delete untriaged open drifts whose only owning scans are ``scan_config_ids``.

    Call before deleting those ``ScanConfig`` rows. Drifts with another owning
    scan survive, triaged or noted rows keep their history, and unowned rows stay.
    """
    if not scan_config_ids:
        return 0
    result = await session.execute(delete_orphaned_drifts_stmt(table, scan_config_ids))
    return int(getattr(result, "rowcount", 0) or 0)
