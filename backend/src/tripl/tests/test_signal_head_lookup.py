"""The signal classifier looks up series heads per scope, whatever their age."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from tripl.models.event import Event
from tripl.models.event_metric import EventMetric
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.scan_config import ScanConfig
from tripl.tests._series_reads import _seed, _series_reads
from tripl.worker.tasks.metrics import signals

_NOW = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
_SCOPES = ("project_total", "event_type", "event")


def _seed_outages(session: Session, silent_for: timedelta) -> tuple[ScanConfig, dict[str, str]]:
    """A live scan with one more event (and its type) silent since ``silent_for`` ago."""
    config, event_ids = _seed(session, 2)
    down = session.get(Event, event_ids[1])
    assert down is not None
    onset = _NOW - silent_for
    for owner in ({"event_id": down.id}, {"event_type_id": down.event_type_id}):
        (column, value), *_ = owner.items()
        session.query(EventMetric).filter(getattr(EventMetric, column) == value).delete()
        session.add(
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                bucket=onset - timedelta(hours=1),
                count=50,
                **owner,
            )
        )
        session.add(
            MetricAnomaly(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                scope_type="event" if column == "event_id" else "event_type",
                scope_ref=str(value),
                bucket=onset,
                actual_count=0,
                expected_count=50,
                stddev=1,
                z_score=-50,
                direction="drop",
                **owner,
            )
        )
    session.commit()
    return config, {"event": str(down.id), "event_type": str(down.event_type_id)}


@pytest.mark.parametrize("days", [1, 30, 179, 400])
def test_a_running_outage_stays_open_however_old_the_last_bucket_is(
    sync_session: Session, days: int
) -> None:
    config, refs = _seed_outages(sync_session, timedelta(days=days))

    active = signals._get_latest_active_anomalies(sync_session, config)

    assert set(active) == set(refs.items())


def test_no_lookup_aggregates_the_scans_whole_history(sync_session: Session) -> None:
    config, _ = _seed_outages(sync_session, timedelta(hours=3))

    with _series_reads(sync_session) as reads:
        signals._get_latest_active_anomalies(sync_session, config)
        signals._get_visible_signal_scope_keys(sync_session, config.id)

    assert [sql for sql in reads if "GROUP BY" in sql] == []


def test_heads_are_the_newest_stored_bucket_of_each_asked_scope(sync_session: Session) -> None:
    config, event_ids = _seed(sync_session, 2)
    events = [sync_session.get(Event, event_id) for event_id in event_ids]
    assert events[0] is not None and events[1] is not None
    newest = _NOW - timedelta(hours=1)
    asked = {
        ("project_total", str(config.id)),
        ("event_type", str(events[0].event_type_id)),
        ("event", str(events[0].id)),
        # Nothing stored for it, so it has no head.
        ("event", str(uuid.uuid4())),
    }

    heads = signals._get_latest_metric_buckets(sync_session, config.id, asked)

    assert {scope_type for scope_type, _ in heads} == set(_SCOPES)
    assert len(heads) == len(_SCOPES)
    assert {signals.to_utc(bucket) for bucket in heads.values()} == {newest}
