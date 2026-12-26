"""A ``RenderRequest`` from transient rows, for tests that render without a database."""

from __future__ import annotations

import uuid
from collections.abc import Mapping

from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.project import Project
from tripl.services.alerting.alerting_rendering import ItemFacts
from tripl.worker.tasks.alerts_messages import RenderRequest


def render_request(
    delivery: AlertDelivery,
    *,
    destination: AlertDestination | None = None,
    rule: AlertRule | None = None,
    scan_name: str = "main",
    project: Project | None = None,
    project_timezone: str | None = None,
    digest: bool = False,
    facts: Mapping[uuid.UUID, ItemFacts] | None = None,
    bucket_intervals: Mapping[uuid.UUID, str | None] | None = None,
) -> RenderRequest:
    project = project or Project(id=delivery.project_id, name="AI", slug="ai", description="")
    if project_timezone is not None:
        project.timezone = project_timezone
    return RenderRequest(
        delivery=delivery,
        destination=destination or AlertDestination(id=uuid.uuid4(), type="slack", name="#a"),
        rule=rule or AlertRule(id=uuid.uuid4(), name="rule"),
        scan_name=scan_name,
        project=project,
        digest=digest,
        facts=facts
        or {
            item_id: ItemFacts(bucket_interval=interval)
            for item_id, interval in (bucket_intervals or {}).items()
        },
    )
