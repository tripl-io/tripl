"""A demo that keeps collecting shows an open signal at any hour.

A demo paused for two days, or one with ``DEMO_RUNTIME_ENABLED=false``, can
still run out of open signals until its next collection.

A build scores up to the earliest incident hour at most 22 hours old, or a
23-hour-old one when there is none (``pipeline._alert_split``), and later hours
wait for the next scheduled
collection, hours away. Under a 24-hour open-signal window that signal closed at
13:00, 14:00 or 15:00 UTC the next day, before today's incident was scored, and
the Anomalies page was empty. One example: a demo built at 13:55 on 2026-12-22,
the day after a two-hour incident, was empty from 14:00.

One build, read at several instants: a build per instant would be far too slow.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.orm import Session

from tripl.core.demo_warehouse.calendar import incidents_between
from tripl.models.organization import DEFAULT_ORG_ID
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.demo.builders.alerts import FLAKY_RULE_NAME
from tripl.worker.tasks.metrics.signals import _alert_recent_window

#: The day after a two-hour incident, five minutes before its signals turned a
#: day old.
BUILT_AT = datetime(2026, 12, 22, 13, 55, tzinfo=UTC)

READ_AT = (
    BUILT_AT,
    # Across the hour boundary that emptied the page.
    datetime(2026, 12, 22, 14, 0, 1, tzinfo=UTC),
    datetime(2026, 12, 22, 14, 4, 55, tzinfo=UTC),
    # Six hours of collection cooldown after today's incident became scorable.
    datetime(2026, 12, 22, 20, 0, tzinfo=UTC),
    # Across the day boundary.
    datetime(2026, 12, 22, 23, 59, tzinfo=UTC),
    datetime(2026, 12, 23, 0, 1, tzinfo=UTC),
)


class _Now:
    instant = BUILT_AT


class _ClockMeta(type):
    def __instancecheck__(cls, instance: object) -> bool:
        return isinstance(instance, datetime)


class _Clock(datetime, metaclass=_ClockMeta):
    @classmethod
    def now(cls, tz: tzinfo | None = None) -> datetime:
        return _Now.instant if tz is not None else _Now.instant.replace(tzinfo=None)


def _pin_the_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """``datetime.now`` in every loaded ``tripl`` module answers ``_Now.instant``."""
    for name, module in list(sys.modules.items()):
        ours = name == "tripl" or (name.startswith("tripl.") and ".tests" not in name)
        if ours and getattr(module, "datetime", None) is datetime:
            monkeypatch.setattr(module, "datetime", _Clock)


async def test_a_demo_shows_an_open_signal_across_hour_and_day_boundaries(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The premise of BUILT_AT: yesterday's incident ran for two hours.
    yesterday = BUILT_AT.replace(hour=0, minute=0) - timedelta(days=1)
    (incident,) = incidents_between(yesterday, yesterday + timedelta(days=1))
    assert incident.end - incident.start == timedelta(hours=2)

    _Now.instant = BUILT_AT
    # The pin reaches loaded modules only: load what the build runs first.
    import tripl.core.adapters.demo_memory
    import tripl.worker.tasks.lifecycle
    import tripl.worker.tasks.metrics.tasks
    import tripl.worker.tasks.scan  # noqa: F401

    _pin_the_clock(monkeypatch)
    created = await client.post("/api/v1/projects/demo")
    assert created.status_code == 202, created.text
    assert created.json()["generation_status"] == "ready", created.json()
    # needs_verdict=true is what the Anomalies page lists by default.
    slug = created.json()["slug"]
    url = f"/api/v1/projects/{slug}/anomalies/signals?expanded=true&needs_verdict=true"

    empty: list[str] = []
    for instant in READ_AT:
        _Now.instant = instant
        response = await client.get(url)
        assert response.status_code == 200, response.text
        if not response.json():
            empty.append(instant.isoformat())
    assert not empty, f"no open signal at {empty}"


async def test_a_demo_files_alerts_when_dispatch_crosses_the_24h_boundary(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A demo dispatching after 14:00 UTC still alerts on yesterday's incident."""
    yesterday = BUILT_AT.replace(hour=0, minute=0) - timedelta(days=1)
    (incident,) = incidents_between(yesterday, yesterday + timedelta(days=1))
    assert incident.end - incident.start == timedelta(hours=2)

    _Now.instant = BUILT_AT
    import tripl.core.adapters.demo_memory
    import tripl.services.signals.monitoring_utils
    import tripl.worker.tasks.lifecycle
    import tripl.worker.tasks.metrics.dispatch
    import tripl.worker.tasks.metrics.signals
    import tripl.worker.tasks.metrics.tasks as metrics_tasks
    import tripl.worker.tasks.scan  # noqa: F401

    _pin_the_clock(monkeypatch)
    real_prepare = metrics_tasks._prepare_alert_deliveries

    def _dispatch_after_boundary(*args: Any, **kwargs: Any) -> Any:
        _Now.instant = datetime(2026, 12, 22, 14, 0, 5, tzinfo=UTC)
        return real_prepare(*args, **kwargs)

    monkeypatch.setattr(metrics_tasks, "_prepare_alert_deliveries", _dispatch_after_boundary)

    created = await client.post("/api/v1/projects/demo")
    assert created.status_code == 202, created.text
    assert created.json()["generation_status"] == "ready", created.json()
    slug = created.json()["slug"]

    inbox_resp = await client.get(f"/api/v1/projects/{slug}/alert-inbox")
    assert inbox_resp.status_code == 200, inbox_resp.text
    assert inbox_resp.json()["items"], "demo alert inbox is empty after 14:00 UTC"

    deliveries_resp = await client.get(f"/api/v1/projects/{slug}/alert-deliveries")
    assert deliveries_resp.status_code == 200, deliveries_resp.text
    payload = deliveries_resp.json()
    deliveries = payload["items"] if isinstance(payload, dict) else payload
    assert deliveries, "demo alert deliveries are empty after 14:00 UTC"
    assert any(d.get("rule_name") == FLAKY_RULE_NAME for d in deliveries), (
        f"no volume-anomaly delivery for {FLAKY_RULE_NAME!r}: "
        f"{[d.get('rule_name') for d in deliveries]}"
    )


async def test_alert_recent_window_only_widens_for_demo_projects() -> None:
    """Alert dispatch widens past 24h for demos only and never narrows below 24h."""
    async with TestSessionLocal() as session:
        demo_wide = Project(
            name="Demo Wide",
            slug="demo-alert-window-wide",
            organization_id=DEFAULT_ORG_ID,
            is_demo=True,
        )
        demo_narrow = Project(
            name="Demo Narrow",
            slug="demo-alert-window-narrow",
            organization_id=DEFAULT_ORG_ID,
            is_demo=True,
        )
        regular_wide = Project(
            name="Regular Wide",
            slug="regular-alert-window-wide",
            organization_id=DEFAULT_ORG_ID,
            is_demo=False,
        )
        session.add_all([demo_wide, demo_narrow, regular_wide])
        await session.flush()
        session.add_all(
            [
                ProjectAnomalySettings(project_id=demo_wide.id, recent_signal_window_hours=48),
                ProjectAnomalySettings(project_id=demo_narrow.id, recent_signal_window_hours=6),
                ProjectAnomalySettings(project_id=regular_wide.id, recent_signal_window_hours=48),
            ]
        )
        await session.flush()

        def _check(sync_session: Session) -> None:
            assert _alert_recent_window(sync_session, demo_wide.id) == timedelta(hours=48)
            assert _alert_recent_window(sync_session, demo_narrow.id) is None
            assert _alert_recent_window(sync_session, regular_wide.id) is None

        await session.run_sync(_check)
