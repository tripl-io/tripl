"""The authored half of the demo recipe: its builders, in order.

Its governing rule: **the plan is authored; observations are scanned.** The
builders author what a team writes by hand — the tracking plan, variables, the
warehouse connection, detection settings, the metrics catalog, alerting,
collaboration, branches and the audit trail. Everything observed (volumes,
anomalies, drift, regressions, shadow events, metric values, alert deliveries)
is left to tripl's own pipeline, which :mod:`tripl.services.demo.pipeline` runs
over the demo warehouse between the two functions here. The builders never
commit; the caller owns the transaction.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from tripl.services.demo.builders import (
    activity,
    alerts,
    audit,
    branches,
    catalog,
    collaboration,
    monitoring,
    plan,
    variables,
    warehouse,
)
from tripl.services.demo.context import DemoContext


async def seed_authored_plan(session: AsyncSession, ctx: DemoContext) -> None:
    """Author the plan the scan then reads (no commit)."""
    # Plan schema from the roster: event types, fields, meta fields, every event
    # with its tags, field/meta values and successor, one relation, the
    # event-type owners.
    await plan.build_plan(session, ctx)
    # Variables, their documented values, one per-event override.
    await variables.build_variables(session, ctx)
    # The ``demo`` data source and its catalog scan config.
    await warehouse.build_warehouse(session, ctx)
    # Detection settings, a per-scope override, one field contract.
    await monitoring.build_monitoring(session, ctx)
    # Metrics catalog: the orders fact table and four definitions.
    await catalog.build_catalog(session, ctx)
    # Alerting: the local sink, its flaky twin, a disabled external destination,
    # the firing rule (with filters) and a quiet rule.
    await alerts.build_alerts(session, ctx)
    # Event history, a figma spec, discussion comments.
    await activity.build_activity(session, ctx)
    # Collaboration: the dismissed near-duplicate, watches, docs.
    await collaboration.build_collaboration(session, ctx)


async def finish_authored_content(session: AsyncSession, ctx: DemoContext) -> None:
    """Author what must see main AFTER the pipeline wrote to it (no commit).

    The catalog scan stamps every event's identity, adds the warehouse's columns
    as fields and creates the variables it finds, so a branch whose base snapshot
    was taken before that would open already behind main.
    """
    # One branch merged into main, one open and under review.
    await branches.build_branches(session, ctx)
    # Audit trail for everything above, attributed to the creator. Last: it
    # records only objects that already exist.
    await audit.build_audit(session, ctx)
