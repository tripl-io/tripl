"""Refresh the demo warehouse (scheduled, every five minutes).

Writes the rows of the demo warehouse model up to the end of the current
five-minute slice, backfills after downtime, and keeps the database inside its
retention and size bounds (:mod:`tripl.core.demo_warehouse.writer`). A no-op
when the warehouse is not provisioned or ``DEMO_WAREHOUSE_MODE=memory``.
"""

from __future__ import annotations

from tripl.core.demo_warehouse import writer
from tripl.jobs.catalog import WRITE_DEMO_WAREHOUSE
from tripl.worker.registry import worker_task


@worker_task(WRITE_DEMO_WAREHOUSE)
def write_demo_warehouse() -> dict[str, object]:
    """Write new 5-minute demo warehouse rows and enforce warehouse retention."""
    run = writer.write()
    if run is None:
        return {"skipped": True}
    return {
        "rows_written": run.rows_written,
        "written_through": run.written_through.isoformat(),
        "dropped_days": run.dropped_days,
    }
