"""Rescoring a scan: which anomalies are written, kept, moved and aged out."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from _pytest.monkeypatch import MonkeyPatch
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.registry import set_adapter_factory
from tripl.core.analyzers.event_generator import GenerationResult
from tripl.models.event import Event
from tripl.models.event_metric import EventMetric
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.event_type import EventType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_breakdown_anomaly import MetricBreakdownAnomaly
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.services.scans.source_freshness import DEFAULT_SETTLING, load_settling_delay
from tripl.tests._catalog_seed import add_event
from tripl.tests._fake_warehouse import FakeWarehouse
from tripl.tests._metrics_world import _ANOMALY_BASE, _create_scan_config, _seed_anomaly_scan_state
from tripl.tests._metrics_world import source_never_late as source_never_late
from tripl.worker.tasks.metrics import catalog_sync as metrics_catalog_sync
from tripl.worker.tasks.metrics import tasks as metrics
from tripl.worker.tasks.metrics.coverage import covered_buckets_from_scan_jobs


def test_replace_scope_anomalies_upserts_on_conflict(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The anomaly write upserts on (config, scope, bucket) instead of failing.

    Regression: two concurrent collect_metrics runs for the same config both
    delete + re-insert the same window; a plain INSERT then tripped
    uq_metric_anomaly_scope_bucket and failed the whole job.
    """
    from tripl.core.analyzers.anomaly_detector import SCOPE_EVENT, DetectedAnomaly
    from tripl.worker.tasks.metrics.detect import _replace_scope_anomalies

    bucket = datetime(2026, 6, 15, 9, 0, tzinfo=UTC)
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        event_id = add_event(session, config.project_id).id
        # A row a racing run already committed. The delete window below is set
        # AFTER this bucket on purpose, so the delete cannot clear it first and
        # the insert is forced to hit the unique constraint.
        session.add(
            MetricAnomaly(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                scope_type=SCOPE_EVENT,
                scope_ref=str(event_id),
                event_id=event_id,
                event_type_id=None,
                bucket=bucket,
                actual_count=10,
                expected_count=5.0,
                stddev=1.0,
                z_score=5.0,
                direction="spike",
            )
        )
        session.commit()

        written = _replace_scope_anomalies(
            session,
            scan_config_id=config.id,
            scope_type=SCOPE_EVENT,
            scope_ref=str(event_id),
            evaluation_start=bucket + timedelta(hours=1),
            evaluation_end=bucket + timedelta(hours=2),
            event_id=event_id,
            event_type_id=None,
            anomalies=[
                DetectedAnomaly(
                    bucket=bucket,
                    actual_count=39,
                    expected_count=33.0,
                    stddev=0.15,
                    z_score=4.76,
                    direction="spike",
                )
            ],
        )
        session.commit()

        assert written == 1
        rows = (
            session.execute(
                select(MetricAnomaly).where(
                    MetricAnomaly.scan_config_id == config.id,
                    MetricAnomaly.scope_ref == str(event_id),
                    MetricAnomaly.bucket == bucket,
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 1  # upserted, not duplicated and not crashed
        assert rows[0].actual_count == 39  # row updated to the second run's value


def test_collect_metrics_recalculates_and_clears_metric_anomalies(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config, event_type, event = _seed_anomaly_scan_state(session, base=_ANOMALY_BASE)
        config_id = str(config.id)

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String"},
        count_rows=[
            (_ANOMALY_BASE + timedelta(hours=8), "Login", 10),
            (_ANOMALY_BASE + timedelta(hours=9), "Login", 10),
        ],
    )

    set_adapter_factory(lambda ds: adapter)
    # The window head is held back by DEFAULT_SETTLING,
    # so end it two buckets PAST the hour-10 drop for that drop to be settled and
    # scored on this run rather than deferred to the next one.
    monkeypatch.setattr(
        metrics, "_latest_complete_boundary", lambda delta: _ANOMALY_BASE + timedelta(hours=13)
    )
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: object()
    )

    def fake_generate_events(*args: object, **kwargs: object) -> GenerationResult:
        with sync_session_factory() as session:
            persisted_event = session.get(Event, event.id)
            assert persisted_event is not None
            return GenerationResult(
                columns_analyzed=1,
                col_meta={"event_name": {"is_json": False, "is_low": True}},
                events_by_name={"event_name=Login": persisted_event},
            )

    monkeypatch.setattr(metrics_catalog_sync, "generate_events", fake_generate_events)

    first_result = metrics.collect_metrics.run(config_id)
    assert first_result["anomalies_detected"] == 3
    assert first_result["signals_added"] == 3

    with sync_session_factory() as session:
        anomalies = session.execute(select(MetricAnomaly)).scalars().all()
        assert {(anomaly.scope_type, anomaly.direction) for anomaly in anomalies} == {
            ("project_total", "drop"),
            ("event_type", "drop"),
            ("event", "drop"),
        }
        assert {anomaly.bucket for anomaly in anomalies} == {_ANOMALY_BASE + timedelta(hours=10)}

    repeated_result = metrics.collect_metrics.run(config_id)
    assert repeated_result["anomalies_detected"] == 3
    assert repeated_result["signals_added"] == 0
    assert repeated_result["signals_removed"] == 0

    # An incremental window starts after hour 10, so the late row needs a wider one.
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (
            _ANOMALY_BASE + timedelta(hours=8),
            _ANOMALY_BASE + timedelta(hours=13),
            False,
        ),
    )
    adapter.count_rows = [
        (_ANOMALY_BASE + timedelta(hours=8), "Login", 10),
        (_ANOMALY_BASE + timedelta(hours=9), "Login", 10),
        (_ANOMALY_BASE + timedelta(hours=10), "Login", 10),
    ]
    second_result = metrics.collect_metrics.run(config_id)
    assert second_result["anomalies_detected"] == 0
    assert second_result["signals_added"] == 0
    assert second_result["signals_removed"] == 3

    with sync_session_factory() as session:
        anomalies = session.execute(select(MetricAnomaly)).scalars().all()
        assert anomalies == []


def test_replace_scope_anomalies_persists_effective_stddev_and_detector_kind(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """MetricAnomaly rows carry the C3 columns sourced from the DetectedAnomaly."""
    from tripl.core.analyzers.anomaly_detector import SCOPE_EVENT, DetectedAnomaly
    from tripl.worker.tasks.metrics.detect import _replace_scope_anomalies

    bucket = datetime(2026, 6, 15, 9, 0, tzinfo=UTC)
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        event_id = add_event(session, config.project_id).id
        _replace_scope_anomalies(
            session,
            scan_config_id=config.id,
            scope_type=SCOPE_EVENT,
            scope_ref=str(event_id),
            evaluation_start=bucket,
            evaluation_end=bucket + timedelta(hours=1),
            event_id=event_id,
            event_type_id=None,
            anomalies=[
                DetectedAnomaly(
                    bucket=bucket,
                    actual_count=0,
                    expected_count=10.0,
                    stddev=0.5,
                    z_score=-8.0,
                    direction="drop",
                    effective_stddev=2.5,
                    kind="rolling",
                )
            ],
        )
        session.commit()

        row = session.execute(select(MetricAnomaly)).scalar_one()
        assert row.effective_stddev == 2.5
        assert row.detector_kind == "rolling"


def test_replace_scope_breakdown_anomalies_persists_detector_fields(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """MetricBreakdownAnomaly rows carry the C3 columns from the DetectedAnomaly."""
    from tripl.core.analyzers.anomaly_detector import SCOPE_EVENT, DetectedAnomaly
    from tripl.worker.tasks.metrics.detect import _replace_scope_breakdown_anomalies

    bucket = datetime(2026, 6, 15, 9, 0, tzinfo=UTC)
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        event_id = add_event(session, config.project_id).id
        _replace_scope_breakdown_anomalies(
            session,
            scan_config_id=config.id,
            scope_type=SCOPE_EVENT,
            scope_ref=str(event_id),
            breakdown_column="platform",
            breakdown_value="ios",
            is_other=False,
            evaluation_start=bucket,
            evaluation_end=bucket + timedelta(hours=1),
            event_id=event_id,
            event_type_id=None,
            anomalies=[
                DetectedAnomaly(
                    bucket=bucket,
                    actual_count=99,
                    expected_count=10.0,
                    stddev=1.0,
                    z_score=9.0,
                    direction="spike",
                    effective_stddev=3.3,
                    kind="phase",
                )
            ],
        )
        session.commit()

        row = session.execute(select(MetricBreakdownAnomaly)).scalar_one()
        assert row.effective_stddev == 3.3
        assert row.detector_kind == "phase"


def test_platform_share_shift_creates_distinct_parity_anomaly(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A platform share drop is detectable even while total volume is flat."""
    from tripl.worker.tasks.metrics.detect import _recalculate_metric_breakdown_anomalies

    base = datetime(2026, 1, 1, 0, 0)
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session, base=base)
        config.platform_column = "platform"
        settings = session.execute(
            select(ProjectAnomalySettings).where(
                ProjectAnomalySettings.project_id == config.project_id
            )
        ).scalar_one()
        settings.detect_project_total = False
        settings.detect_event_types = False
        settings.min_history_buckets = 7
        settings.baseline_window_buckets = 7
        settings.sigma_threshold = 3.0

        event_metrics = session.execute(
            select(EventMetric).where(EventMetric.event_id == event.id)
        ).scalars()
        for metric in event_metrics:
            metric.count = 100

        for hour in range(10):
            session.add(
                EventMetricBreakdown(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    event_id=event.id,
                    event_type_id=None,
                    bucket=base + timedelta(hours=hour),
                    breakdown_column="platform",
                    breakdown_value="ios",
                    is_other=False,
                    count=10 if hour == 9 else 50,
                )
            )
        session.flush()

        detected = _recalculate_metric_breakdown_anomalies(
            session,
            config,
            evaluation_start=base + timedelta(hours=9),
            evaluation_end=base + timedelta(hours=10),
        )

        rows = (
            session.execute(
                select(MetricBreakdownAnomaly).where(
                    MetricBreakdownAnomaly.breakdown_value == "ios"
                )
            )
            .scalars()
            .all()
        )

        assert detected == 2
        assert {row.kind for row in rows} == {"volume", "parity"}
        parity = next(row for row in rows if row.kind == "parity")
        assert parity.actual_count == pytest.approx(0.1)
        assert parity.expected_count == pytest.approx(0.5)


def test_platform_disappearance_creates_parity_drop_only_when_bucket_is_covered(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A missing numerator means 0% share when collection covered the bucket,
    but remains missing data when that bucket was never collected."""
    from tripl.worker.tasks.metrics.detect import _recalculate_metric_breakdown_anomalies

    base = datetime(2026, 1, 1, 0, 0)
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session, base=base)
        config.platform_column = "platform"
        settings = session.execute(
            select(ProjectAnomalySettings).where(
                ProjectAnomalySettings.project_id == config.project_id
            )
        ).scalar_one()
        settings.detect_project_total = False
        settings.detect_event_types = False
        settings.min_history_buckets = 7
        settings.baseline_window_buckets = 7
        settings.sigma_threshold = 3.0

        for metric in session.execute(
            select(EventMetric).where(EventMetric.event_id == event.id)
        ).scalars():
            metric.count = 100

        # iOS is 50% for the baseline, then has no numerator row at hour 9.
        for hour in range(9):
            session.add(
                EventMetricBreakdown(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    event_id=event.id,
                    event_type_id=None,
                    bucket=base + timedelta(hours=hour),
                    breakdown_column="platform",
                    breakdown_value="ios",
                    is_other=False,
                    count=50,
                )
            )
        session.flush()

        all_covered = {base + timedelta(hours=hour) for hour in range(10)}
        detected = _recalculate_metric_breakdown_anomalies(
            session,
            config,
            evaluation_start=base + timedelta(hours=9),
            evaluation_end=base + timedelta(hours=10),
            covered_buckets=all_covered,
        )
        rows = (
            session.execute(
                select(MetricBreakdownAnomaly).where(
                    MetricBreakdownAnomaly.breakdown_value == "ios"
                )
            )
            .scalars()
            .all()
        )

        assert detected == 2
        parity = next(row for row in rows if row.kind == "parity")
        assert parity.actual_count == 0
        assert parity.expected_count == pytest.approx(0.5)
        session.commit()
        session.expunge_all()
        persisted_config = session.get(ScanConfig, config.id)
        assert persisted_config is not None

        # The same absent numerator must not become a synthetic zero when the
        # collection coverage contract says hour 9 was never observed.
        detected_with_gap = _recalculate_metric_breakdown_anomalies(
            session,
            persisted_config,
            evaluation_start=base + timedelta(hours=9),
            evaluation_end=base + timedelta(hours=10),
            covered_buckets=all_covered - {base + timedelta(hours=9)},
        )
        remaining = (
            session.execute(
                select(MetricBreakdownAnomaly).where(
                    MetricBreakdownAnomaly.breakdown_value == "ios"
                )
            )
            .scalars()
            .all()
        )

        assert detected_with_gap == 0
        assert remaining == []


def test_collect_breakdown_scope_keys_excludes_app_versions(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """App-version series are observational; regular breakdowns stay monitored."""
    from tripl.core.analyzers.anomaly_detector import SCOPE_EVENT
    from tripl.worker.tasks.metrics.detect import _collect_breakdown_scope_keys

    base = datetime(2026, 1, 1, 0, 0)
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session, base=base)
        config.app_version_column = "app_version"
        for hour in range(10):
            bucket = base + timedelta(hours=hour)
            session.add_all(
                [
                    # Mature release: it must still stay out of the generic detector.
                    EventMetricBreakdown(
                        id=uuid.uuid4(),
                        scan_config_id=config.id,
                        event_id=event.id,
                        event_type_id=None,
                        bucket=bucket,
                        breakdown_column="app_version",
                        breakdown_value="2.0.0",
                        is_other=False,
                        count=100,
                    ),
                    # Immature dev build is excluded for the same semantic reason.
                    EventMetricBreakdown(
                        id=uuid.uuid4(),
                        scan_config_id=config.id,
                        event_id=event.id,
                        event_type_id=None,
                        bucket=bucket,
                        breakdown_column="app_version",
                        breakdown_value="9.9.9",
                        is_other=False,
                        count=1,
                    ),
                    # A different breakdown column must NOT be gated.
                    EventMetricBreakdown(
                        id=uuid.uuid4(),
                        scan_config_id=config.id,
                        event_id=event.id,
                        event_type_id=None,
                        bucket=bucket,
                        breakdown_column="platform",
                        breakdown_value="ios",
                        is_other=False,
                        count=1,
                    ),
                ]
            )
        session.commit()

        keys = _collect_breakdown_scope_keys(
            session,
            scan_config_id=config.id,
            history_from=base,
            evaluation_start=base,
            evaluation_end=base + timedelta(hours=10),
            scope_type=SCOPE_EVENT,
            app_version_column="app_version",
        )

    pairs = {(column, value) for _e, _t, column, value, _o in keys}
    assert ("app_version", "2.0.0") not in pairs
    assert ("app_version", "9.9.9") not in pairs
    assert ("platform", "ios") in pairs  # other columns untouched


def test_recalculate_breakdown_anomalies_purges_app_version_rows(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A recompute removes legacy version markers without disabling real breakdowns."""
    from tripl.core.analyzers.anomaly_detector import SCOPE_EVENT
    from tripl.worker.tasks.metrics.detect import _recalculate_metric_breakdown_anomalies

    base = datetime(2026, 1, 1, 0, 0)
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session, base=base)
        config.app_version_column = "app_version"
        config.metric_breakdown_columns = ["country"]
        settings = session.execute(
            select(ProjectAnomalySettings).where(
                ProjectAnomalySettings.project_id == config.project_id
            )
        ).scalar_one()
        settings.detect_project_total = False
        settings.detect_event_types = False
        settings.min_history_buckets = 7
        settings.baseline_window_buckets = 7
        settings.sigma_threshold = 3.0

        for hour in range(10):
            count = 1 if hour == 9 else 50
            session.add_all(
                [
                    EventMetricBreakdown(
                        id=uuid.uuid4(),
                        scan_config_id=config.id,
                        event_id=event.id,
                        event_type_id=None,
                        bucket=base + timedelta(hours=hour),
                        breakdown_column="country",
                        breakdown_value="US",
                        is_other=False,
                        count=count,
                    ),
                    EventMetricBreakdown(
                        id=uuid.uuid4(),
                        scan_config_id=config.id,
                        event_id=event.id,
                        event_type_id=None,
                        bucket=base + timedelta(hours=hour),
                        breakdown_column="app_version",
                        breakdown_value="2.0.0",
                        is_other=False,
                        count=count,
                    ),
                ]
            )
        session.add(
            MetricBreakdownAnomaly(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                scope_type=SCOPE_EVENT,
                scope_ref=str(event.id),
                event_id=event.id,
                event_type_id=None,
                bucket=base + timedelta(hours=9),
                breakdown_column="app_version",
                breakdown_value="2.0.0",
                is_other=False,
                actual_count=1,
                expected_count=50,
                stddev=1,
                z_score=-49,
                direction="drop",
            )
        )
        session.flush()

        detected = _recalculate_metric_breakdown_anomalies(
            session,
            config,
            evaluation_start=base + timedelta(hours=9),
            evaluation_end=base + timedelta(hours=10),
        )
        rows = list(
            session.execute(
                select(MetricBreakdownAnomaly).where(
                    MetricBreakdownAnomaly.scan_config_id == config.id,
                    MetricBreakdownAnomaly.scope_type == SCOPE_EVENT,
                )
            ).scalars()
        )

    assert detected == 1
    assert {(row.breakdown_column, row.breakdown_value) for row in rows} == {("country", "US")}


def test_recalculate_metric_anomalies_excludes_uncovered_gap(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A missing bucket inside real coverage flags as a drop, but the same
    missing bucket left OUT of ``covered_buckets`` (a collection gap) is excluded
    instead of zero-filled into a fake drop (C2)."""
    from tripl.worker.tasks.metrics.detect import _recalculate_metric_anomalies

    base = _ANOMALY_BASE  # recent so the age-out horizon never fires
    eval_start = base
    eval_end = base + timedelta(hours=11)  # includes the missing hour-10 bucket
    with sync_session_factory() as session:
        config, _event_type, _event = _seed_anomaly_scan_state(session, base=base)

        covered_full = {base + timedelta(hours=h) for h in range(11)}
        flagged = _recalculate_metric_anomalies(
            session,
            config,
            evaluation_start=eval_start,
            evaluation_end=eval_end,
            covered_buckets=covered_full,
        )
        session.commit()
        assert flagged > 0  # the covered gap zero-fills and reads as a drop

        covered_gap = {base + timedelta(hours=h) for h in range(10)}  # hour 10 uncovered
        excluded = _recalculate_metric_anomalies(
            session,
            config,
            evaluation_start=eval_start,
            evaluation_end=eval_end,
            covered_buckets=covered_gap,
        )
        session.commit()
        assert excluded == 0  # collection gap excluded, no fake drop


def test_recalculate_metric_anomalies_trailing_reeval_clears_backfilled_bucket(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A stale flag on a bucket that has since been re-collected with healthy
    data is cleared when the trailing re-eval window covers it."""
    from tripl.core.analyzers.anomaly_detector import SCOPE_EVENT
    from tripl.worker.tasks.metrics.detect import _recalculate_metric_anomalies

    base = _ANOMALY_BASE  # recent so the age-out horizon never fires
    stale_bucket = base + timedelta(hours=9)  # has healthy data (count=10) now
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session, base=base)
        session.add(
            MetricAnomaly(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                scope_type=SCOPE_EVENT,
                scope_ref=str(event.id),
                event_id=event.id,
                event_type_id=None,
                bucket=stale_bucket,
                actual_count=0,
                expected_count=10.0,
                stddev=1.0,
                z_score=-10.0,
                direction="drop",
            )
        )
        session.commit()

        _recalculate_metric_anomalies(
            session,
            config,
            evaluation_start=base,
            evaluation_end=base + timedelta(hours=10),
            covered_buckets={base + timedelta(hours=h) for h in range(10)},
        )
        session.commit()

        remaining = (
            session.execute(
                select(MetricAnomaly).where(
                    MetricAnomaly.event_id == event.id,
                    MetricAnomaly.bucket == stale_bucket,
                )
            )
            .scalars()
            .all()
        )
        assert remaining == []  # backfilled bucket re-evaluated → stale flag gone


# Production geometry: hourly grid, sigma 4.0, min_expected_count 50. The scope
# below runs at ~20/h through the small hours, which is BELOW that gate, so the
# bucket where it stops behaving normally cannot itself be flagged and the
# announcement necessarily lands several buckets later.
_OUTAGE_SIGMA = 4.0
_OUTAGE_MIN_EXPECTED = 50
# 02:00 on day 28. Day 28 leaves a full 504-bucket history (three weekly cycles,
# ``required_history_buckets`` for a 1h grid) in front of the death.
_OUTAGE_DEATH_HOUR = 24 * 28 + 2
_OUTAGE_HORIZON_HOURS = _OUTAGE_DEATH_HOUR + 24
# A whole number of days back from midnight, so the hour offsets below really are
# clock hours; recent enough that the 180-day age-out never fires.
_OUTAGE_BASE = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(
    days=30
)


def _quiet_night_count(hour: int) -> int:
    """Dead 00:00-02:00, a thin ~20/h trickle 02:00-06:00, then ~500/h all day."""
    hour_of_day = hour % 24
    if hour_of_day < 2:
        return 0
    if hour_of_day < 6:
        return 20
    return 500


def _seed_dying_quiet_night_event(session: Session, *, base: datetime) -> tuple[ScanConfig, Event]:
    config = _create_scan_config(session, with_event_type=True)
    session.add(
        ProjectAnomalySettings(
            project_id=config.project_id,
            anomaly_detection_enabled=True,
            sigma_threshold=_OUTAGE_SIGMA,
            min_expected_count=_OUTAGE_MIN_EXPECTED,
        )
    )
    assert config.event_type_id is not None
    event = Event(
        id=uuid.uuid4(),
        project_id=config.project_id,
        event_type_id=config.event_type_id,
        name="event_name=Checkout",
        description="",
        status="implemented",
    )
    session.add(event)

    # Only the non-empty buckets are stored; the detector zero-fills the grid,
    # exactly as a real collection leaves an empty hour unrecorded.
    for hour in range(_OUTAGE_DEATH_HOUR):
        count = _quiet_night_count(hour)
        if not count:
            continue
        session.add(
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                event_id=event.id,
                event_type_id=None,
                bucket=base + timedelta(hours=hour),
                count=count,
            )
        )
    session.commit()
    return config, event


def _stored_outage_buckets(session: Session, config: ScanConfig, event: Event) -> list[datetime]:
    from tripl.core.analyzers.anomaly_detector import SCOPE_EVENT

    return sorted(
        session.execute(
            select(MetricAnomaly.bucket).where(
                MetricAnomaly.scan_config_id == config.id,
                MetricAnomaly.scope_type == SCOPE_EVENT,
                MetricAnomaly.scope_ref == str(event.id),
            )
        ).scalars()
    )


def test_outage_row_survives_every_window_position_past_its_anchor(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The outage keeps its ONE row as the evaluation window slides past the anchor.

    ``_collapse_outage_runs`` gates on the anchor — the bucket where the scope
    stopped behaving normally — but announces at the first FLAGGED bucket at or
    after it, which for a scope whose anchor phase sits below
    ``min_expected_count`` is hours later. The evaluation window then advances one
    bucket per collection, so there is always a pass whose window starts AFTER the
    anchor and still CONTAINS the announced row: it declines to announce, and a
    caller that clears its whole window would take the outage's only row with it.
    Nothing would ever write it back — every later pass starts later still — so
    the event would go silent on the page, the badge, the bell and the drilldown.

    Deliberately steps one bucket at a time: the detector-level sibling in
    ``test_anomaly_detector`` jumps a full day past the anchor and skips every
    window position where the deletion actually happens.
    """
    from tripl.worker.tasks.metrics.detect import _recalculate_metric_anomalies

    base = _OUTAGE_BASE
    anchor = base + timedelta(hours=_OUTAGE_DEATH_HOUR)
    horizon = base + timedelta(hours=_OUTAGE_HORIZON_HOURS)

    with sync_session_factory() as session:
        config, event = _seed_dying_quiet_night_event(session, base=base)

        # The pass whose window contains the anchor announces the outage once.
        _recalculate_metric_anomalies(
            session,
            config,
            evaluation_start=anchor,
            evaluation_end=horizon,
        )
        session.commit()
        announced = _stored_outage_buckets(session, config, event)
        assert len(announced) == 1, "the outage is announced exactly once"
        announced_bucket = announced[0]
        # The announcement is DOWNSTREAM of the anchor — the premise of the bug.
        # The anchor's own phase expects ~20/h, under the min_expected_count gate,
        # so no detector path is allowed to flag it.
        assert announced_bucket > anchor

        # Every subsequent collection advances the window by exactly one bucket.
        # Walk it across the anchor..announcement span and one bucket beyond.
        announced_hour = round((announced_bucket - base).total_seconds() / 3600)
        for hour in range(_OUTAGE_DEATH_HOUR + 1, announced_hour + 2):
            _recalculate_metric_anomalies(
                session,
                config,
                evaluation_start=base + timedelta(hours=hour),
                evaluation_end=horizon,
            )
            session.commit()
            assert _stored_outage_buckets(session, config, event) == [announced_bucket], (
                f"the outage lost its only row when the window started at hour {hour} "
                f"(announced at {announced_bucket}, anchor at {anchor})"
            )


def _seed_dying_quiet_night_breakdown(
    session: Session, *, base: datetime
) -> tuple[ScanConfig, EventType]:
    """The breakdown twin of ``_seed_dying_quiet_night_event``.

    Here it is a single ``platform=ios`` slice of an event type that dies, so the
    outage collapse runs over the BREAKDOWN series. Same quiet-night shape and
    same production geometry, so the announcement lands downstream of the anchor
    for the same reason.
    """
    config = _create_scan_config(session, with_event_type=True)
    config.metric_breakdown_columns = ["platform"]
    assert config.event_type_id is not None
    session.add(
        ProjectAnomalySettings(
            project_id=config.project_id,
            anomaly_detection_enabled=True,
            sigma_threshold=_OUTAGE_SIGMA,
            min_expected_count=_OUTAGE_MIN_EXPECTED,
            # Only the event-type breakdown lane is under test. The other two
            # would re-score the very same rows under different scope keys and
            # cost a full seasonal fit per pass for nothing.
            detect_project_total=False,
            detect_events=False,
        )
    )
    event_type = session.get(EventType, config.event_type_id)
    assert event_type is not None

    # Only the non-empty buckets are stored; the detector zero-fills the grid,
    # exactly as a real collection leaves an empty hour unrecorded.
    for hour in range(_OUTAGE_DEATH_HOUR):
        count = _quiet_night_count(hour)
        if not count:
            continue
        session.add(
            EventMetricBreakdown(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                event_id=None,
                event_type_id=event_type.id,
                bucket=base + timedelta(hours=hour),
                breakdown_column="platform",
                breakdown_value="ios",
                is_other=False,
                count=count,
            )
        )
    session.commit()
    return config, event_type


def _stored_breakdown_outage_buckets(
    session: Session, config: ScanConfig, event_type: EventType
) -> list[datetime]:
    from tripl.core.analyzers.anomaly_detector import SCOPE_EVENT_TYPE

    return sorted(
        session.execute(
            select(MetricBreakdownAnomaly.bucket).where(
                MetricBreakdownAnomaly.scan_config_id == config.id,
                MetricBreakdownAnomaly.scope_type == SCOPE_EVENT_TYPE,
                MetricBreakdownAnomaly.scope_ref == str(event_type.id),
                MetricBreakdownAnomaly.breakdown_column == "platform",
                MetricBreakdownAnomaly.breakdown_value == "ios",
            )
        ).scalars()
    )


def test_breakdown_outage_row_survives_every_window_position_past_its_anchor(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A breakdown outage keeps its ONE row as the window slides past the anchor.

    Identical defect to the scope-level twin above, on the second surface that
    persists by DELETE-then-INSERT: a count-shaped breakdown series goes through
    the same ``_collapse_outage_runs``, so its outage is announced once, at a
    bucket downstream of the anchor, and every later pass declines to re-announce
    it. ``_replace_scope_breakdown_anomalies`` used to clear its whole evaluation
    window unconditionally, so the pass whose window starts after the anchor but
    still contains the announced row deleted the platform slice's only marker and
    nothing ever wrote it back.
    """
    from tripl.worker.tasks.metrics.detect import _recalculate_metric_breakdown_anomalies

    base = _OUTAGE_BASE
    anchor = base + timedelta(hours=_OUTAGE_DEATH_HOUR)
    horizon = base + timedelta(hours=_OUTAGE_HORIZON_HOURS)

    with sync_session_factory() as session:
        config, event_type = _seed_dying_quiet_night_breakdown(session, base=base)

        # The pass whose window contains the anchor announces the outage once.
        _recalculate_metric_breakdown_anomalies(
            session,
            config,
            evaluation_start=anchor,
            evaluation_end=horizon,
        )
        session.commit()
        announced = _stored_breakdown_outage_buckets(session, config, event_type)
        assert len(announced) == 1, "the breakdown outage is announced exactly once"
        announced_bucket = announced[0]
        # The announcement is DOWNSTREAM of the anchor — the premise of the bug.
        assert announced_bucket > anchor

        # Every subsequent collection advances the window by exactly one bucket.
        announced_hour = round((announced_bucket - base).total_seconds() / 3600)
        for hour in range(_OUTAGE_DEATH_HOUR + 1, announced_hour + 2):
            _recalculate_metric_breakdown_anomalies(
                session,
                config,
                evaluation_start=base + timedelta(hours=hour),
                evaluation_end=horizon,
            )
            session.commit()
            assert _stored_breakdown_outage_buckets(session, config, event_type) == [
                announced_bucket
            ], (
                f"the breakdown outage lost its only row when the window started at "
                f"hour {hour} (announced at {announced_bucket}, anchor at {anchor})"
            )


def test_recalculate_skips_sub_threshold_scopes_but_ages_out_stale_rows(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """a scope whose MAX(count) sits below ``min_expected_count`` is
    prefiltered — no history load, no detector call — yet a stale anomaly row
    inside the evaluation window is still cleared via the empty-replace path."""
    from tripl.core.analyzers.anomaly_detector import SCOPE_EVENT
    from tripl.worker.tasks.metrics import detect as metrics_detect

    base = _ANOMALY_BASE  # recent so the age-out horizon never fires
    stale_bucket = base + timedelta(hours=9)
    with sync_session_factory() as session:
        config, event_type, event = _seed_anomaly_scan_state(session, base=base)
        # Raise the floor far above the seeded count=10 series: every event and
        # event-type scope becomes provably silent (2*10=20 < 50).
        settings_row = session.execute(
            select(ProjectAnomalySettings).where(
                ProjectAnomalySettings.project_id == config.project_id
            )
        ).scalar_one()
        settings_row.min_expected_count = 50
        session.add(
            MetricAnomaly(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                scope_type=SCOPE_EVENT,
                scope_ref=str(event.id),
                event_id=event.id,
                event_type_id=None,
                bucket=stale_bucket,
                actual_count=0,
                expected_count=10.0,
                stddev=1.0,
                z_score=-10.0,
                direction="drop",
            )
        )
        # A second event with a stale anomaly row and NO EventMetric rows at
        # all: reachable only through the anomaly-side union of
        # _collect_scope_ids, so it exercises the .get(id, 0.0) default in the
        # prefilter (max-count map has no entry for it).
        quiet_event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=event_type.id,
            name="event_name=WentQuiet",
            description="",
            status="implemented",
        )
        session.add(quiet_event)
        session.add(
            MetricAnomaly(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                scope_type=SCOPE_EVENT,
                scope_ref=str(quiet_event.id),
                event_id=quiet_event.id,
                event_type_id=None,
                bucket=stale_bucket,
                actual_count=0,
                expected_count=10.0,
                stddev=1.0,
                z_score=-10.0,
                direction="drop",
            )
        )
        session.commit()

        detector_calls: list[int] = []
        real_detect = metrics_detect.detect_anomalies

        def counting_detect(*args: object, **kwargs: object) -> object:
            detector_calls.append(1)
            return real_detect(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(metrics_detect, "detect_anomalies", counting_detect)

        detected = metrics_detect._recalculate_metric_anomalies(
            session,
            config,
            evaluation_start=base,
            evaluation_end=base + timedelta(hours=10),
            covered_buckets={base + timedelta(hours=h) for h in range(10)},
        )
        session.commit()

        assert detected == 0
        # Only the project-total rollup reached the detector (it has no
        # prefilter); the event-type and event loops skipped it entirely.
        assert len(detector_calls) == 1
        remaining = (
            session.execute(select(MetricAnomaly).where(MetricAnomaly.scan_config_id == config.id))
            .scalars()
            .all()
        )
        # Both stale flags aged out by the skip path: the sub-threshold scope
        # with live metric rows AND the anomaly-only scope with none.
        assert remaining == []


def test_covered_buckets_from_scan_jobs_unions_completed_windows(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Coverage is the union of every COMPLETED job window and the current run;
    failed/incomplete jobs never mark a bucket as covered."""
    base = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    delta = timedelta(hours=1)
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        session.add(
            ScanJob(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                status=ScanJobStatus.completed.value,
                result_summary={
                    "time_from": base.isoformat(),
                    "time_to": (base + delta * 3).isoformat(),
                },
            )
        )
        session.add(
            ScanJob(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                status=ScanJobStatus.failed.value,
                result_summary={
                    "time_from": (base + delta * 5).isoformat(),
                    "time_to": (base + delta * 7).isoformat(),
                },
            )
        )
        session.commit()

        # ``history_from`` is required: it is the oldest bucket the caller's
        # detector pass can consult, and both reads are over the config's whole
        # lifetime without it. Both seeded jobs carry a server-defaulted
        # ``created_at`` of now, far above this horizon.
        covered = covered_buckets_from_scan_jobs(
            session,
            scan_config_id=config.id,
            delta=delta,
            history_from=base - timedelta(days=30),
            current_window=(base + delta * 10, base + delta * 11),
        )
        # The same config asked about as a FOREIGN one: no window was claimed,
        # so ``presence_before`` bounds the stored-bucket read on its own.
        foreign_covered = covered_buckets_from_scan_jobs(
            session,
            scan_config_id=config.id,
            delta=delta,
            history_from=base - timedelta(days=30),
            presence_before=base + delta * 11,
        )

    assert base in covered
    assert base + delta in covered
    assert base + delta * 2 in covered
    assert base + delta * 5 not in covered  # failed job window is not coverage
    assert base + delta * 10 in covered  # the current run's window is always covered
    # No current run to credit, so the bucket it would have written is not covered.
    assert base + delta * 10 not in foreign_covered


def test_recalculate_metric_anomalies_withholds_still_filling_head_of_window(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """the collection window ends at the last COMPLETE clock hour,
    but the warehouse is still delivering that hour. With no allowance the
    zero-filled newest bucket is scored and reads as a drop; a 2h ingestion
    allowance holds the newest two buckets back for a later scan to score."""
    from tripl.worker.tasks.metrics.detect import _recalculate_metric_anomalies

    base = _ANOMALY_BASE
    eval_start = base
    eval_end = base + timedelta(hours=11)  # hour 10 has no rows yet
    covered = {base + timedelta(hours=hour) for hour in range(11)}
    with sync_session_factory() as session:
        config, _event_type, _event = _seed_anomaly_scan_state(session, base=base)

        scored_immediately = _recalculate_metric_anomalies(
            session,
            config,
            evaluation_start=eval_start,
            evaluation_end=eval_end,
            covered_buckets=covered,
        )
        session.commit()

        withheld = _recalculate_metric_anomalies(
            session,
            config,
            evaluation_start=eval_start,
            evaluation_end=eval_end,
            covered_buckets=covered,
            settling_delay=timedelta(hours=2),
        )
        session.commit()

        remaining = (
            session.execute(select(MetricAnomaly).where(MetricAnomaly.scan_config_id == config.id))
            .scalars()
            .all()
        )

    assert scored_immediately > 0  # today's behavior: the still-filling bucket flags
    assert withheld == 0
    assert remaining == []  # and the row the unsettled pass wrote is cleared


def test_ingestion_settling_delay_reads_the_project_setting(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """the settling allowance is a per-project knob, not a constant.

    A project with no monitoring settings row keeps the historical two hours;
    once the row exists the scan honours whatever the operator configured,
    including 0 (score every collected bucket immediately).
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session)

        assert load_settling_delay(session, config.project_id) == DEFAULT_SETTLING

        settings = ProjectAnomalySettings(
            project_id=config.project_id,
            anomaly_detection_enabled=True,
            anomaly_ingestion_settling_minutes=45,
        )
        session.add(settings)
        session.commit()

        assert load_settling_delay(session, config.project_id) == timedelta(minutes=45)

        settings.anomaly_ingestion_settling_minutes = 0
        session.commit()

        assert load_settling_delay(session, config.project_id) == timedelta(0)


def test_breakdown_recalculate_skips_sub_threshold_scopes_but_ages_out_stale_rows(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """the breakdown pass gets the same prefilter as the volume pass.

    ``detect_anomalies`` already early-exits on a provably-silent count series,
    but the breakdown loops paid for the ~500-bucket history load first — one
    query per silent (scope, column, value) triple, every run. The scopes are
    still replaced with an empty anomaly list, so stale window rows age out.
    """
    from tripl.core.analyzers.anomaly_detector import SCOPE_EVENT
    from tripl.worker.tasks.metrics import detect as metrics_detect

    base = _ANOMALY_BASE
    stale_bucket = base + timedelta(hours=9)
    with sync_session_factory() as session:
        config, event_type, event = _seed_anomaly_scan_state(session, base=base)
        config.metric_breakdown_columns = ["platform"]
        settings_row = session.execute(
            select(ProjectAnomalySettings).where(
                ProjectAnomalySettings.project_id == config.project_id
            )
        ).scalar_one()
        # 2 * 10 < 50: every breakdown series below is provably silent.
        settings_row.min_expected_count = 50
        for hour in range(10):
            bucket = base + timedelta(hours=hour)
            session.add(
                EventMetricBreakdown(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    event_id=event.id,
                    event_type_id=None,
                    bucket=bucket,
                    breakdown_column="platform",
                    breakdown_value="ios",
                    is_other=False,
                    count=10,
                )
            )
            session.add(
                EventMetricBreakdown(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    event_id=None,
                    event_type_id=event_type.id,
                    bucket=bucket,
                    breakdown_column="platform",
                    breakdown_value="ios",
                    is_other=False,
                    count=10,
                )
            )
        session.add(
            MetricBreakdownAnomaly(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                scope_type=SCOPE_EVENT,
                scope_ref=str(event.id),
                event_id=event.id,
                event_type_id=None,
                bucket=stale_bucket,
                breakdown_column="platform",
                breakdown_value="ios",
                is_other=False,
                actual_count=0,
                expected_count=10.0,
                stddev=1.0,
                z_score=-10.0,
                direction="drop",
            )
        )
        session.commit()

        history_loads: list[str] = []
        real_load = metrics_detect._load_breakdown_scope_points

        def counting_load(*args: object, **kwargs: object) -> object:
            history_loads.append(str(kwargs.get("scope_type")))
            return real_load(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(metrics_detect, "_load_breakdown_scope_points", counting_load)

        detected = metrics_detect._recalculate_metric_breakdown_anomalies(
            session,
            config,
            evaluation_start=base,
            evaluation_end=base + timedelta(hours=10),
            covered_buckets={base + timedelta(hours=h) for h in range(10)},
        )
        session.commit()

        assert detected == 0
        # Only the project-total rollup still loads history: its series SUMS
        # across event types, so no per-row MAX bounds it. The event-type and
        # event breakdown series were skipped before the load.
        assert history_loads == ["project_total"]

        remaining = (
            session.execute(
                select(MetricBreakdownAnomaly).where(
                    MetricBreakdownAnomaly.scan_config_id == config.id
                )
            )
            .scalars()
            .all()
        )
        assert remaining == []


def test_recalculate_metric_anomalies_honours_per_scope_override(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A false-positive ratchet is only worth storing if detection reads it.

    The ratchet writes an ``AnomalyScopeOverride`` keyed the way an anomaly keys
    itself — (scan_config_id, scope_type, scope_ref) — so the scope an operator
    dismissed gets stricter and every OTHER scope keeps its previous
    sensitivity. Previously the ratchet raised the project-wide setting
    instead, so one click silenced scopes nobody had complained about.
    """
    from tripl.core.analyzers.anomaly_detector import SCOPE_EVENT, SCOPE_EVENT_TYPE
    from tripl.models.anomaly_scope_override import AnomalyScopeOverride
    from tripl.worker.tasks.metrics.detect import _recalculate_metric_anomalies

    base = _ANOMALY_BASE
    eval_start = base
    eval_end = base + timedelta(hours=11)  # includes the missing hour-10 bucket
    covered = {base + timedelta(hours=h) for h in range(11)}

    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session, base=base)

        _recalculate_metric_anomalies(
            session,
            config,
            evaluation_start=eval_start,
            evaluation_end=eval_end,
            covered_buckets=covered,
        )
        session.commit()
        flagged_scopes = {
            row.scope_type
            for row in session.execute(
                select(MetricAnomaly).where(MetricAnomaly.scan_config_id == config.id)
            ).scalars()
        }
        # Baseline: the zero-filled gap reads as a drop on both scopes.
        assert SCOPE_EVENT in flagged_scopes
        assert SCOPE_EVENT_TYPE in flagged_scopes

        session.add(
            AnomalyScopeOverride(
                id=uuid.uuid4(),
                project_id=config.project_id,
                scan_config_id=config.id,
                scope_type=SCOPE_EVENT,
                scope_ref=str(event.id),
                scope_name=event.name,
                sigma_threshold=3.0,
                min_expected_count=1000,
                false_positive_count=1,
            )
        )
        session.commit()

        _recalculate_metric_anomalies(
            session,
            config,
            evaluation_start=eval_start,
            evaluation_end=eval_end,
            covered_buckets=covered,
        )
        session.commit()

        after = {
            row.scope_type
            for row in session.execute(
                select(MetricAnomaly).where(MetricAnomaly.scan_config_id == config.id)
            ).scalars()
        }

    # The overridden scope goes quiet; the event-type scope, which nobody
    # dismissed, still flags the very same gap.
    assert SCOPE_EVENT not in after
    assert SCOPE_EVENT_TYPE in after
