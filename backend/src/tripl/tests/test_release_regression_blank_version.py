"""Traffic with no app version is not a release.

A NULL in the app-version column is stored as breakdown value ``''``. Treated as
a version it activated like any other, sorted lowest, and — with exactly one
real release active — became the baseline, so every event sent only by the
versionless traffic (web, server-side, old SDKs) was reported "missing in
release X vs <blank>".
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.models import Base
from tripl.models.event import Event
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.release_regression import ReleaseRegression
from tripl.tests.test_metrics_tasks import _create_scan_config
from tripl.worker.tasks.metrics.regression import _recalculate_release_regressions


@pytest.fixture
def factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'blank_version.db'}")
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


def _event(session: Session, project_id: uuid.UUID, event_type_id: uuid.UUID, name: str) -> Event:
    event = Event(
        id=uuid.uuid4(),
        project_id=project_id,
        event_type_id=event_type_id,
        name=f"event_name={name}",
        description="",
        status="implemented",
    )
    session.add(event)
    return event


def test_versionless_traffic_is_never_the_baseline_release(
    factory: sessionmaker[Session],
) -> None:
    with factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        config.app_version_column = "app_version"
        assert config.event_type_id is not None
        web_only = _event(session, config.project_id, config.event_type_id, "WebPageView")
        app_only = _event(session, config.project_id, config.event_type_id, "AppOpen")
        session.commit()

        # Twenty days of steady traffic: 40% has no version, 60% is the one
        # mobile release this window has seen.
        start = datetime(2026, 1, 1)
        for hour in range(20 * 24):
            bucket = start + timedelta(hours=hour)
            for event_id, version, count in (
                (web_only.id, "", 400),
                (app_only.id, "15.8.0", 600),
            ):
                session.add(
                    EventMetricBreakdown(
                        id=uuid.uuid4(),
                        scan_config_id=config.id,
                        event_id=event_id,
                        event_type_id=None,
                        bucket=bucket,
                        breakdown_column="app_version",
                        breakdown_value=version,
                        is_other=False,
                        count=count,
                    )
                )
        session.commit()

        _recalculate_release_regressions(session, config)
        session.commit()

        rows = session.execute(select(ReleaseRegression)).scalars().all()
        assert [(row.version, row.previous_version, row.kind) for row in rows] == []
