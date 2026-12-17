"""A digest honours the rule as saved NOW, not as it was when the line was buffered.

On a daily cadence the hold window is a day. A rule tightened in that window
(Spikes off, a higher minimum change) used to keep shipping what it had matched
under its old settings: the inbox showed "+109% spike" under a drops-only rule.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.models import Base
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_pending_item import AlertPendingItem
from tripl.models.alert_rule import AlertRule
from tripl.tests.test_alert_digest_delivery import (
    _ALWAYS_DUE,
    _fire_anomaly,
    _run_flush,
    _seed,
)
from tripl.worker.tasks.metrics import dispatch as metrics_dispatch


@pytest.fixture
def sync_session_factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'digest_rule_edit.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
        Base.metadata.drop_all(engine)
    finally:
        engine.dispose()


def _buffer_then_edit(factory: sessionmaker[Session], **edit: object) -> None:
    with factory() as session:
        config, _destination, rule, event_type = _seed(
            session,
            cron=_ALWAYS_DUE,
            last_flushed_at=datetime.now(UTC) - timedelta(hours=2),
        )
        # Spike of 200 against an expectation of 10: +1900%.
        _fire_anomaly(session, config, event_type, actual=200.0)
        metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        session.commit()
        assert len(session.execute(select(AlertPendingItem)).scalars().all()) == 1

        saved = session.get(AlertRule, rule.id)
        for field, value in edit.items():
            setattr(saved, field, value)
        session.commit()


@pytest.mark.parametrize(
    "edit",
    [
        {"notify_on_spike": False},
        {"min_percent_delta": 5000.0},
        # The reported shape: a drops-only rule at a 70% minimum.
        {"notify_on_spike": False, "notify_on_drop": True, "min_percent_delta": 70.0},
        {"include_event_types": False},
    ],
)
def test_a_rule_tightened_during_the_hold_window_drops_what_no_longer_matches(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    edit: dict[str, object],
) -> None:
    _buffer_then_edit(sync_session_factory, **edit)

    result, enqueued = _run_flush(monkeypatch, sync_session_factory)

    assert result["flushed"] == 0
    assert enqueued == []
    with sync_session_factory() as session:
        assert session.execute(select(AlertDelivery)).scalars().all() == []
        # Claimed and dropped, like a mute: not held for the next window.
        assert session.execute(select(AlertPendingItem)).scalars().all() == []


def test_an_untouched_rule_still_ships_its_digest(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _buffer_then_edit(sync_session_factory, notify_on_drop=False)

    result, enqueued = _run_flush(monkeypatch, sync_session_factory)

    assert result["flushed"] == 1
    assert len(enqueued) == 1


def test_the_threshold_scores_the_latest_reading_not_the_peak(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _buffer_then_edit(sync_session_factory, min_percent_delta=70.0)
    with sync_session_factory() as session:
        row = session.execute(select(AlertPendingItem)).scalars().one()
        # Latest reading +10%, peak +1900%: the line quotes the peak, but the
        # reading that fired is below the minimum.
        row.expected_count = 10.0
        row.actual_count = 11.0
        row.peak_bucket = row.bucket
        row.peak_expected_count = 10.0
        row.peak_actual_count = 200.0
        session.commit()

    result, enqueued = _run_flush(monkeypatch, sync_session_factory)

    assert result["flushed"] == 0
    assert enqueued == []
    with sync_session_factory() as session:
        assert session.execute(select(AlertPendingItem)).scalars().all() == []
