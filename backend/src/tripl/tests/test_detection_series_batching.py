"""Detection reads one scope type's series in batches, not one query per series."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.core.analyzers.anomaly_detector import (
    SCOPE_EVENT,
    SCOPE_EVENT_TYPE,
    SCOPE_PROJECT_TOTAL,
)
from tripl.core.bucketing import to_utc
from tripl.models.event import Event
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_breakdown_anomaly import MetricBreakdownAnomaly
from tripl.models.scan_config import ScanConfig
from tripl.tests._series_reads import (
    _BASE,
    _BUCKETS,
    _HOUR,
    _PLATFORMS,
    _WINDOW,
    _seed,
    _series_reads,
    _spike_offset,
)
from tripl.worker.tasks.metrics import detect

_EVAL_START = _BASE + _HOUR * (_BUCKETS - _WINDOW)
_EVAL_END = _BASE + _HOUR * _BUCKETS


def _detect(session: Session, config: ScanConfig) -> None:
    for recalculate in (
        detect._recalculate_metric_anomalies,
        detect._recalculate_metric_breakdown_anomalies,
    ):
        recalculate(session, config, evaluation_start=_EVAL_START, evaluation_end=_EVAL_END)
    session.commit()


def test_the_number_of_history_queries_does_not_grow_with_the_series(sync_session: Session) -> None:
    counts = []
    for events in (1, 6):
        config, _ = _seed(sync_session, events)
        with _series_reads(sync_session) as reads:
            _detect(sync_session, config)
        counts.append(len(reads))

    assert counts[0] == counts[1]


def _stored(session: Session, config: ScanConfig) -> list[tuple[object, ...]]:
    volume = session.scalars(
        select(MetricAnomaly).where(MetricAnomaly.scan_config_id == config.id)
    ).all()
    breakdown = session.scalars(
        select(MetricBreakdownAnomaly).where(MetricBreakdownAnomaly.scan_config_id == config.id)
    ).all()
    return sorted(
        [
            (r.scope_type, r.scope_ref, "", "", to_utc(r.bucket), r.direction, r.z_score)
            for r in volume
        ]
        + [
            (
                r.scope_type,
                r.scope_ref,
                r.breakdown_value,
                str(r.kind),
                to_utc(r.bucket),
                r.direction,
                r.z_score,
            )
            for r in breakdown
        ]
    )


def test_every_series_keeps_its_own_points_at_any_batch_size(
    sync_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, event_ids = _seed(sync_session, 5)
    results = []
    for size in (1, 2, 50):
        monkeypatch.setattr(detect, "_SERIES_BATCH", size)
        _detect(sync_session, config)
        results.append(_stored(sync_session, config))

    assert results[0] == results[1] == results[2]
    spikes = {
        (row[1], row[2], row[4])
        for row in results[0]
        if row[0] == SCOPE_EVENT and row[5] == "spike"
    }
    for index, event_id in enumerate(event_ids):
        bucket = _BASE + _HOUR * _spike_offset(index)
        for value in ("", *_PLATFORMS):
            assert (str(event_id), value, bucket) in spikes


@pytest.mark.parametrize("scope_type", [SCOPE_PROJECT_TOTAL, SCOPE_EVENT_TYPE, SCOPE_EVENT])
def test_a_breakdown_value_named_like_the_other_bucket_stays_its_own_series(
    sync_session: Session, scope_type: str
) -> None:
    config, event_ids = _seed(sync_session, 1)
    event = sync_session.get(Event, event_ids[0])
    assert event is not None
    owner = {"event_id": event.id} if scope_type == SCOPE_EVENT else {}
    owner = owner or {"event_type_id": event.event_type_id}
    sync_session.add_all(
        EventMetricBreakdown(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            bucket=_BASE,
            breakdown_column="country",
            breakdown_value="Other",
            is_other=is_other,
            count=count,
            **owner,
        )
        for is_other, count in ((False, 3), (True, 40))
    )
    sync_session.commit()
    ref = {
        SCOPE_PROJECT_TOTAL: str(config.id),
        SCOPE_EVENT_TYPE: str(event.event_type_id),
        SCOPE_EVENT: str(event.id),
    }[scope_type]
    keys = [(ref, "country", "Other", False), (ref, "country", "Other", True)]

    series = detect._load_breakdown_scope_points(
        sync_session,
        scan_config_id=config.id,
        scope_type=scope_type,
        keys=keys,
        history_from=_BASE,
        time_to=_EVAL_END,
    )

    assert {key: [p.count for p in points] for key, points in series.items()} == {
        keys[0]: [3],
        keys[1]: [40],
    }


@pytest.mark.parametrize(("columns", "expected"), [([], False), (["country"], True)])
def test_the_event_breakdown_gate_reads_no_stored_series(
    sync_session: Session, columns: list[str], expected: bool
) -> None:
    config, event_ids = _seed(sync_session, 1)
    foreign, foreign_ids = _seed(sync_session, 1)
    for event_id, value in ((event_ids[0], columns), (foreign_ids[0], ["country"])):
        event = sync_session.get(Event, event_id)
        assert event is not None
        event.metric_breakdown_columns = value
    config.platform_column = None
    sync_session.commit()

    with _series_reads(sync_session) as reads:
        found = detect._project_has_event_breakdown_columns(sync_session, config.project_id)

    assert found is expected
    assert reads == []
