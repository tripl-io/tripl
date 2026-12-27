"""The daily usage ping (``telemetry_service``): a no-op while it is off."""

from __future__ import annotations

from typing import Any

from tripl.jobs.catalog import SEND_TELEMETRY
from tripl.services.settings import telemetry_service
from tripl.worker.db import run_in_worker_session
from tripl.worker.registry import worker_task


@worker_task(SEND_TELEMETRY)
def send_telemetry() -> dict[str, Any]:
    """Send the daily anonymous telemetry ping when telemetry is enabled."""
    reason = telemetry_service.inactive_reason()
    if reason is not None:
        return {"sent": False, "reason": reason}
    return run_in_worker_session(telemetry_service.send)
