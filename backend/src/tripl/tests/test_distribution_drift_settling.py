"""Distribution-drift alerts judge the newest SETTLED bucket, not the one still filling.

The collector scores every bucket of the window, and the newest one is the head
the warehouse is still filling. Late rows that arrive unevenly across values
(mobile batches trailing web traffic) make that partial mix read "significant",
so a drift alert fired on data the next run corrected. The volume detector holds
its head back by the project's ingestion-settling allowance; drift did not.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from tripl.models import Base
from tripl.models.distribution_drift import DistributionDrift
from tripl.models.domain_enums import DistributionDriftBand
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.tests.test_metrics_tasks import _create_scan_config
from tripl.worker.tasks.metrics import signals as metrics_signals

_HOUR = timedelta(hours=1)
# The newest collected bucket of an hourly scan: [23:00, 24:00).
_NEWEST = datetime(2026, 1, 1, 23, tzinfo=UTC)


@pytest.fixture
def factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'drift_settling.db'}")
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


def _band(significant: bool) -> DistributionDriftBand:
    return DistributionDriftBand.significant if significant else DistributionDriftBand.stable


def _row(scan_config_id: uuid.UUID, bucket: datetime, *, significant: bool) -> DistributionDrift:
    return DistributionDrift(
        id=uuid.uuid4(),
        scan_config_id=scan_config_id,
        event_type_id=None,
        field_name="platform",
        bucket=bucket,
        psi=0.32 if significant else 0.01,
        band=(
            DistributionDriftBand.significant if significant else DistributionDriftBand.stable
        ).value,
        baseline_total=1000,
        current_total=650,
        top_movers=[],
    )


def _candidate_buckets(session: Session, config_id: uuid.UUID) -> list[datetime]:
    from tripl.models.scan_config import ScanConfig

    config = session.get(ScanConfig, config_id)
    assert config is not None
    return [
        candidate.bucket.replace(tzinfo=UTC)
        for candidate in metrics_signals._get_active_distribution_drift_candidates(
            session, config
        ).values()
    ]


def test_a_partial_newest_bucket_does_not_alert(factory: sessionmaker[Session]) -> None:
    """Default allowance (120 minutes) on an hourly grid withholds two buckets."""
    with factory() as session:
        config = _create_scan_config(session)
        session.add_all(
            [
                _row(config.id, _NEWEST - 2 * _HOUR, significant=False),
                _row(config.id, _NEWEST - _HOUR, significant=True),
                _row(config.id, _NEWEST, significant=True),
            ]
        )
        session.commit()
        assert _candidate_buckets(session, config.id) == []


def test_a_settled_shift_still_alerts(factory: sessionmaker[Session]) -> None:
    with factory() as session:
        config = _create_scan_config(session)
        session.add_all(
            [
                _row(config.id, _NEWEST - 3 * _HOUR, significant=False),
                _row(config.id, _NEWEST - 2 * _HOUR, significant=True),
                _row(config.id, _NEWEST - _HOUR, significant=False),
                _row(config.id, _NEWEST, significant=False),
            ]
        )
        session.commit()
        assert _candidate_buckets(session, config.id) == [_NEWEST - 2 * _HOUR]


def test_no_allowance_judges_the_newest_bucket(factory: sessionmaker[Session]) -> None:
    with factory() as session:
        config = _create_scan_config(session)
        session.add(
            ProjectAnomalySettings(
                project_id=config.project_id, anomaly_ingestion_settling_minutes=0
            )
        )
        session.add_all(
            [
                _row(config.id, _NEWEST - _HOUR, significant=False),
                _row(config.id, _NEWEST, significant=True),
            ]
        )
        session.commit()
        assert _candidate_buckets(session, config.id) == [_NEWEST]
