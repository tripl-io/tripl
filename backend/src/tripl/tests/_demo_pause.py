"""A paused demo project and one dispatcher pass."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import NamedTuple

from _pytest.monkeypatch import MonkeyPatch
from sqlalchemy.orm import Session

import tripl.worker.app  # noqa: F401
from tripl.models.data_source import DataSource
from tripl.models.event_metric import EventMetric
from tripl.models.event_type import EventType
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.worker.tasks.metrics import schedule as metrics_schedule
from tripl.worker.tasks.metrics import tasks as metrics_tasks


class _Seeded(NamedTuple):
    project_id: uuid.UUID
    scan_config_id: uuid.UUID


def _seed_scan_config(
    session: Session,
    *,
    now: datetime,
    is_demo: bool,
    seeded_at: datetime | None = None,
    last_accessed: datetime | None = None,
) -> _Seeded:
    """A due, off-cooldown scan config — exactly what a paused demo looks like.

    The stored history stops ``DEMO_COLLECTION_COOLDOWN_HOURS + 2`` hours back,
    which is what happens once nobody looks at the demo: the config is due
    (its newest bucket's exclusive end is well below the current hour boundary) and
    nothing but the gate under test can change that. The one job on the config is a
    dispatcher collection older than the cooldown, so the cooldown is deliberately
    NOT what decides these tests' outcome.

    Every name is uuid-suffixed because ``projects.slug`` and ``data_sources.name``
    are globally unique and this helper is called more than once per engine.
    """
    tag = uuid.uuid4().hex[:8]
    project = Project(
        id=uuid.uuid4(),
        name=f"Batch5 demopause {tag}",
        slug=f"batch5-demopause-{tag}",
        description="",
        is_demo=is_demo,
        demo_seeded_at=seeded_at,
        demo_last_accessed_at=last_accessed,
    )
    data_source = DataSource(
        id=uuid.uuid4(),
        # The demo warehouse, as a recipe-5 demo reads it. (A demo still on an
        # older recipe's ``synthetic`` source is frozen and never dispatched at
        # all, paused or not.)
        name=f"Batch5 demopause DS {tag}",
        db_type="demo",
        host="demo-warehouse",
        port=0,
        database_name="demo",
        username="",
        password_encrypted="",
    )
    # Parents first, flushed, so the children below cannot be sent ahead of the
    # rows their foreign keys point at.
    session.add_all([project, data_source])
    session.flush()

    event_type = EventType(
        id=uuid.uuid4(),
        project_id=project.id,
        name=f"structured-{tag}",
        display_name="Structured",
        description="",
    )
    config = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=data_source.id,
        project_id=project.id,
        name=f"Demo events {tag}",
        base_query="SELECT event_time, event_name FROM events",
        time_column="event_time",
        cardinality_threshold=100,
        interval="1h",
    )
    session.add_all([event_type, config])
    session.flush()

    stale_hours = metrics_schedule.DEMO_COLLECTION_COOLDOWN_HOURS + 2
    session.add_all(
        [
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                event_id=None,
                event_type_id=event_type.id,
                bucket=now.replace(minute=0, second=0, microsecond=0)
                - timedelta(hours=stale_hours),
                count=4200,
            ),
            ScanJob(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                status=ScanJobStatus.completed.value,
                created_at=now - timedelta(hours=stale_hours),
                completed_at=now - timedelta(hours=stale_hours),
                # The positive ``mode`` stamp is what marks a job as this
                # dispatcher's own scheduled collection; no ``time_to``, so the
                # watermark contributes nothing and due-ness rests on the bucket.
                result_summary={"mode": metrics_tasks.METRICS_COLLECTION_MODE},
            ),
        ]
    )
    session.commit()
    return _Seeded(project_id=project.id, scan_config_id=config.id)


def _run_dispatcher(monkeypatch: MonkeyPatch) -> tuple[dict[str, int], list[tuple[str, str]]]:
    """Run ``check_metrics_due`` against the test DB, capturing what it dispatched."""
    dispatched: list[tuple[str, str]] = []
    monkeypatch.setattr(
        metrics_schedule.collect_metrics,
        "delay",
        lambda scan_config_id, scan_job_id: dispatched.append((scan_config_id, scan_job_id)),
    )
    return metrics_schedule.check_metrics_due.run(), dispatched
