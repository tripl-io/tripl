"""One ``collect_metrics`` run: rows, breakdowns, row limits, settling and failure."""

import uuid
from datetime import datetime, timedelta

import pytest
from _pytest.monkeypatch import MonkeyPatch
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.registry import set_adapter_factory
from tripl.core.analyzers.event_generator import GenerationResult
from tripl.core.errors import CollectionError
from tripl.jobs.catalog import COLLECT_METRICS
from tripl.models.distribution_drift import DistributionDrift
from tripl.models.event import Event
from tripl.models.event_metric import EventMetric
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.services.scans.source_freshness import DEFAULT_SETTLING
from tripl.tests._fake_warehouse import FakeWarehouse
from tripl.tests._metrics_world import _create_scan_config
from tripl.tests._metrics_world import source_never_late as source_never_late
from tripl.worker.tasks._errors import user_facing_error
from tripl.worker.tasks.metrics import catalog_sync as metrics_catalog_sync
from tripl.worker.tasks.metrics import chunk_processing as metrics_chunk_processing
from tripl.worker.tasks.metrics import tasks as metrics


def test_collect_metrics_skips_job_cancelled_before_start(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A job cancelled while queued must not run or be flipped back to running."""
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        job = ScanJob(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            status=ScanJobStatus.cancelled.value,
        )
        session.add(job)
        session.commit()
        config_id = str(config.id)
        job_id = str(job.id)

    def _no_adapter(*args: object, **kwargs: object) -> object:
        raise AssertionError("adapter must not be built for a cancelled job")

    set_adapter_factory(_no_adapter)

    result = metrics.collect_metrics.run(config_id, job_id)

    assert result == {"cancelled": True, "scan_config_id": config_id}
    with sync_session_factory() as session:
        reloaded = session.get(ScanJob, uuid.UUID(job_id))
        assert reloaded is not None
        assert reloaded.status == ScanJobStatus.cancelled.value
        assert reloaded.started_at is None


def test_collect_metrics_reuses_existing_pending_job(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        job = ScanJob(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            status=ScanJobStatus.pending.value,
        )
        session.add(job)
        session.commit()
        config_id = str(config.id)
        job_id = str(job.id)

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String"},
        count_rows=[],
    )

    def fake_analyze_cardinality(*args: object, **kwargs: object) -> object:
        return object()

    def fake_generate_events(*args: object, **kwargs: object) -> GenerationResult:
        return GenerationResult(columns_analyzed=1)

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(metrics_catalog_sync, "analyze_cardinality", fake_analyze_cardinality)
    monkeypatch.setattr(
        metrics_catalog_sync,
        "generate_events",
        fake_generate_events,
    )

    result = metrics.collect_metrics.run(config_id, job_id)

    assert result["event_metrics"] == 0
    assert result["type_metrics"] == 0
    assert result["signals_added"] == 0

    with sync_session_factory() as session:
        jobs = (
            session.execute(select(ScanJob).where(ScanJob.scan_config_id == uuid.UUID(config_id)))
            .scalars()
            .all()
        )

    assert len(jobs) == 1
    assert str(jobs[0].id) == job_id
    assert jobs[0].status == ScanJobStatus.completed.value
    assert jobs[0].started_at is not None
    assert jobs[0].completed_at is not None
    assert jobs[0].result_summary is not None
    assert jobs[0].result_summary["columns_analyzed"] == 1


def test_collect_metrics_persists_sanitized_error_on_failure(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A driver failure during collection must not leak host/port/library text
    into the job's user-facing error_message (full detail stays in the logs)."""
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        job = ScanJob(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            status=ScanJobStatus.pending.value,
        )
        session.add(job)
        session.commit()
        config_id = str(config.id)
        job_id = str(job.id)

    adapter = FakeWarehouse(
        connection_error=TimeoutError(
            "clickhouse-connect: HTTPConnectionPool("
            "host='warehouse.internal', port=8123): Read timed out. "
            "(read timeout=30)"
        ),
    )

    set_adapter_factory(lambda ds: adapter)

    with pytest.raises(TimeoutError):
        metrics.collect_metrics.run(config_id, job_id)

    with sync_session_factory() as session:
        reloaded = session.get(ScanJob, uuid.UUID(job_id))
        assert reloaded is not None
        assert reloaded.status == ScanJobStatus.failed.value
        assert reloaded.completed_at is not None
        assert reloaded.error_message == "Scan failed: the data source did not respond in time."
        assert "warehouse.internal" not in reloaded.error_message
        assert "8123" not in reloaded.error_message
        assert "clickhouse" not in reloaded.error_message.lower()
        assert "read timed out" not in reloaded.error_message.lower()


def test_collect_metrics_replaces_metric_rows_in_window(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.event_type_id is not None
        login_event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Login",
            description="",
            status="implemented",
        )
        stale_event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Old",
            description="",
            status="implemented",
        )
        bucket = datetime(2026, 1, 1, 10)
        session.add_all(
            [
                login_event,
                stale_event,
                EventMetric(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    event_id=login_event.id,
                    event_type_id=None,
                    bucket=bucket,
                    count=1,
                ),
                EventMetric(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    event_id=stale_event.id,
                    event_type_id=None,
                    bucket=bucket,
                    count=99,
                ),
                EventMetric(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    event_id=None,
                    event_type_id=config.event_type_id,
                    bucket=bucket,
                    count=100,
                ),
            ]
        )
        session.commit()
        config_id = str(config.id)
        login_event_id = login_event.id
        stale_event_id = stale_event.id
        event_type_id = config.event_type_id

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String"},
        count_rows=[(datetime(2026, 1, 1, 10), "Login", 12)],
    )

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (datetime(2026, 1, 1, 10), datetime(2026, 1, 1, 11), False),
    )
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: object()
    )

    def fake_generate_events(*args: object, **kwargs: object) -> GenerationResult:
        with sync_session_factory() as session:
            persisted_event = session.get(Event, login_event_id)
            assert persisted_event is not None
            return GenerationResult(
                columns_analyzed=1,
                col_meta={"event_name": {"is_json": False, "is_low": True}},
                events_by_name={"event_name=Login": persisted_event},
            )

    monkeypatch.setattr(metrics_catalog_sync, "generate_events", fake_generate_events)

    result = metrics.collect_metrics.run(config_id)

    assert result["metrics_deleted"] == 3
    assert result["event_metrics"] == 1
    assert result["type_metrics"] == 1

    with sync_session_factory() as session:
        stale_metric = session.execute(
            select(EventMetric).where(EventMetric.event_id == stale_event_id)
        ).scalar_one_or_none()
        assert stale_metric is None
        login_metric = session.execute(
            select(EventMetric).where(EventMetric.event_id == login_event_id)
        ).scalar_one()
        assert login_metric.count == 12
        type_metric = session.execute(
            select(EventMetric).where(EventMetric.event_type_id == event_type_id)
        ).scalar_one()
        assert type_metric.count == 12


def test_collect_metrics_uses_database_grouped_breakdown_rows(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.event_type_id is not None
        config.metric_breakdown_columns = ["country", "device"]
        config.metric_breakdown_values_limit = 2
        login_event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Login",
            description="",
            status="implemented",
        )
        stale_metric = EventMetricBreakdown(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            event_id=login_event.id,
            event_type_id=None,
            bucket=datetime(2026, 1, 1, 10),
            breakdown_column="country",
            breakdown_value="Old",
            is_other=False,
            count=99,
        )
        session.add_all([login_event, stale_metric])
        session.commit()
        config_id = str(config.id)
        login_event_id = login_event.id
        event_type_id = config.event_type_id

    adapter = FakeWarehouse(
        columns={
            "time": "DateTime",
            "event_name": "String",
            "country": "String",
            "device": "String",
        },
        count_rows=[(datetime(2026, 1, 1, 10), "Login", "US", "mobile", 30)],
        breakdown_count_rows=[
            (
                datetime(2026, 1, 1, 10),
                "country",
                "US",
                False,
                "Login",
                "US",
                "mobile",
                10,
            ),
            (
                datetime(2026, 1, 1, 10),
                "country",
                "Other",
                True,
                "Login",
                "FR",
                "desktop",
                20,
            ),
            (
                datetime(2026, 1, 1, 10),
                "device",
                "mobile",
                False,
                "Login",
                "US",
                "mobile",
                15,
            ),
            (
                datetime(2026, 1, 1, 10),
                "device",
                "Other",
                True,
                "Login",
                "FR",
                "desktop",
                15,
            ),
        ],
    )

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (datetime(2026, 1, 1, 10), datetime(2026, 1, 1, 11), False),
    )
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: object()
    )

    def fake_generate_events(*args: object, **kwargs: object) -> GenerationResult:
        with sync_session_factory() as session:
            persisted_event = session.get(Event, login_event_id)
            assert persisted_event is not None
            return GenerationResult(
                columns_analyzed=2,
                col_meta={"event_name": {"is_json": False, "is_low": True}},
                events_by_name={"event_name=Login": persisted_event},
            )

    monkeypatch.setattr(metrics_catalog_sync, "generate_events", fake_generate_events)

    result = metrics.collect_metrics.run(config_id)

    [breakdown_call] = adapter.calls_to("get_time_bucketed_breakdown_counts_multi")
    assert breakdown_call["breakdown_columns"] == ["country", "device"]
    assert breakdown_call["values_limit"] == 2
    assert breakdown_call["regular_columns"] == ["event_name", "country", "device"]
    assert result["breakdown_event_metrics"] == 4
    assert result["breakdown_type_metrics"] == 4
    assert result["breakdown_metrics_deleted"] == 1

    with sync_session_factory() as session:
        event_breakdowns = (
            session.execute(
                select(EventMetricBreakdown).where(EventMetricBreakdown.event_id == login_event_id)
            )
            .scalars()
            .all()
        )
        assert {
            (row.breakdown_column, row.breakdown_value, row.is_other, row.count)
            for row in event_breakdowns
        } == {
            ("country", "US", False, 10),
            ("country", "Other", True, 20),
            ("device", "mobile", False, 15),
            ("device", "Other", True, 15),
        }
        type_breakdowns = (
            session.execute(
                select(EventMetricBreakdown).where(
                    EventMetricBreakdown.event_type_id == event_type_id
                )
            )
            .scalars()
            .all()
        )
        assert {
            (row.breakdown_column, row.breakdown_value, row.is_other, row.count)
            for row in type_breakdowns
        } == {
            ("country", "US", False, 10),
            ("country", "Other", True, 20),
            ("device", "mobile", False, 15),
            ("device", "Other", True, 15),
        }


def test_collect_metrics_stores_every_app_version_without_collapse(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    # Write path stores every version verbatim; SemVer latest-N retention and the
    # "Other" rollup happen at read time (metrics_service.get_app_version_series),
    # so the kept set stays stable across the whole window regardless of chunking.
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.event_type_id is not None
        config.app_version_column = "app_version"
        login_event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Login",
            description="",
            status="implemented",
        )
        session.add(login_event)
        session.commit()
        config_id = str(config.id)
        login_event_id = login_event.id
        event_type_id = config.event_type_id

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String", "app_version": "String"},
        count_rows=[
            (datetime(2026, 1, 1, 10), "Login", "2.2.0", 10),
            (datetime(2026, 1, 1, 10), "Login", "2.1.0", 8),
            (datetime(2026, 1, 1, 10), "Login", "2.0.0", 5),
            (datetime(2026, 1, 1, 10), "Login", "1.9.0", 3),
        ],
        breakdown_count_rows=[],
    )

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (datetime(2026, 1, 1, 10), datetime(2026, 1, 1, 11), False),
    )
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: object()
    )

    def fake_generate_events(*args: object, **kwargs: object) -> GenerationResult:
        with sync_session_factory() as session:
            persisted_event = session.get(Event, login_event_id)
            assert persisted_event is not None
            return GenerationResult(
                columns_analyzed=2,
                col_meta={"event_name": {"is_json": False, "is_low": True}},
                events_by_name={"event_name=Login": persisted_event},
            )

    monkeypatch.setattr(metrics_catalog_sync, "generate_events", fake_generate_events)

    result = metrics.collect_metrics.run(config_id)

    # Version breakdown is derived from the primary bucketed metric rows, so no
    # extra warehouse breakdown query is needed when generic breakdown columns
    # are absent.
    assert adapter.calls_to("get_time_bucketed_breakdown_counts_multi") == []
    # Every version is stored verbatim (is_other=False); nothing is collapsed at
    # write time regardless of the project's app_version_keep_releases — retention is read-time.
    assert result["breakdown_event_metrics"] == 4
    assert result["breakdown_type_metrics"] == 4

    expected = {
        ("app_version", "2.2.0", False, 10),
        ("app_version", "2.1.0", False, 8),
        ("app_version", "2.0.0", False, 5),
        ("app_version", "1.9.0", False, 3),
    }
    with sync_session_factory() as session:
        event_breakdowns = (
            session.execute(
                select(EventMetricBreakdown).where(EventMetricBreakdown.event_id == login_event_id)
            )
            .scalars()
            .all()
        )
        assert {
            (row.breakdown_column, row.breakdown_value, row.is_other, row.count)
            for row in event_breakdowns
        } == expected
        type_breakdowns = (
            session.execute(
                select(EventMetricBreakdown).where(
                    EventMetricBreakdown.event_type_id == event_type_id
                )
            )
            .scalars()
            .all()
        )
        assert {
            (row.breakdown_column, row.breakdown_value, row.is_other, row.count)
            for row in type_breakdowns
        } == expected


def test_collect_metrics_never_collects_the_version_column_as_a_generic_breakdown(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """An event listing the scan's app_version column takes the version path only.

    The version column already has its own series
    (``_collect_app_version_breakdown_rows``, the test above). Collecting it a
    second time as a generic breakdown wrote the SAME (scope, bucket, column,
    value, is_other) key twice inside one multi-row ON CONFLICT DO UPDATE — a
    cardinality violation on Postgres — and added a generic
    ``('app_version', 'Other', True)`` row the version path neither writes nor
    deletes, which then double-counts in the version series.
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.event_type_id is not None
        config.app_version_column = "app_version"
        login_event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Login",
            description="",
            status="implemented",
            # The stored value this fix has to tolerate: saved back when the
            # event form still offered the column.
            metric_breakdown_columns=["app_version"],
        )
        session.add(login_event)
        session.commit()
        config_id = str(config.id)
        login_event_id = login_event.id
        event_type_id = config.event_type_id

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String", "app_version": "String"},
        count_rows=[
            (datetime(2026, 1, 1, 10), "Login", "2.2.0", 10),
            (datetime(2026, 1, 1, 10), "Login", "2.1.0", 8),
        ],
        breakdown_count_rows=[
            (
                datetime(2026, 1, 1, 10),
                "app_version",
                "Other",
                True,
                "Login",
                "1.0.0",
                18,
            ),
        ],
    )

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (datetime(2026, 1, 1, 10), datetime(2026, 1, 1, 11), False),
    )
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: object()
    )

    def fake_generate_events(*args: object, **kwargs: object) -> GenerationResult:
        with sync_session_factory() as session:
            persisted_event = session.get(Event, login_event_id)
            assert persisted_event is not None
            return GenerationResult(
                columns_analyzed=2,
                col_meta={"event_name": {"is_json": False, "is_low": True}},
                events_by_name={"event_name=Login": persisted_event},
            )

    monkeypatch.setattr(metrics_catalog_sync, "generate_events", fake_generate_events)

    result = metrics.collect_metrics.run(config_id)

    # The configured column is refused before any query is built, so the generic
    # breakdown pass never runs at all -- the "Other" row the fake stands ready
    # to return is unreachable.
    assert adapter.calls_to("get_time_bucketed_breakdown_counts_multi") == []
    assert result["breakdown_event_metrics"] == 2
    assert result["breakdown_type_metrics"] == 2

    expected = {
        ("app_version", "2.2.0", False, 10),
        ("app_version", "2.1.0", False, 8),
    }
    with sync_session_factory() as session:
        event_breakdowns = (
            session.execute(
                select(EventMetricBreakdown).where(EventMetricBreakdown.event_id == login_event_id)
            )
            .scalars()
            .all()
        )
        # The version series is intact and carries no generic rollup row.
        assert {
            (row.breakdown_column, row.breakdown_value, row.is_other, row.count)
            for row in event_breakdowns
        } == expected
        type_breakdowns = (
            session.execute(
                select(EventMetricBreakdown).where(
                    EventMetricBreakdown.event_type_id == event_type_id
                )
            )
            .scalars()
            .all()
        )
        assert {
            (row.breakdown_column, row.breakdown_value, row.is_other, row.count)
            for row in type_breakdowns
        } == expected


def test_collect_metrics_uses_event_level_breakdown_columns(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.event_type_id is not None
        login_event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Login",
            description="",
            status="implemented",
            metric_breakdown_columns=["country"],
        )
        signup_event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Signup",
            description="",
            status="implemented",
        )
        session.add_all([login_event, signup_event])
        session.commit()
        config_id = str(config.id)
        login_event_id = login_event.id
        signup_event_id = signup_event.id

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String", "country": "String"},
        count_rows=[
            (datetime(2026, 1, 1, 10), "Login", "US", 7),
            (datetime(2026, 1, 1, 10), "Signup", "US", 11),
        ],
        breakdown_count_rows=[
            (datetime(2026, 1, 1, 10), "country", "US", False, "Login", "US", 7),
            (datetime(2026, 1, 1, 10), "country", "US", False, "Signup", "US", 11),
        ],
    )

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (datetime(2026, 1, 1, 10), datetime(2026, 1, 1, 11), False),
    )
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: object()
    )

    def fake_generate_events(*args: object, **kwargs: object) -> GenerationResult:
        with sync_session_factory() as session:
            login = session.get(Event, login_event_id)
            signup = session.get(Event, signup_event_id)
            assert login is not None
            assert signup is not None
            return GenerationResult(
                columns_analyzed=1,
                col_meta={"event_name": {"is_json": False, "is_low": True}},
                events_by_name={
                    "event_name=Login": login,
                    "event_name=Signup": signup,
                },
            )

    monkeypatch.setattr(metrics_catalog_sync, "generate_events", fake_generate_events)

    result = metrics.collect_metrics.run(config_id)

    [breakdown_call] = adapter.calls_to("get_time_bucketed_breakdown_counts_multi")
    assert breakdown_call["breakdown_columns"] == ["country"]
    assert breakdown_call["values_limit"] is None
    assert result["breakdown_event_metrics"] == 1
    assert result["breakdown_type_metrics"] == 0

    with sync_session_factory() as session:
        event_breakdowns = session.execute(select(EventMetricBreakdown)).scalars().all()
        assert [
            (row.event_id, row.breakdown_column, row.breakdown_value, row.count)
            for row in event_breakdowns
        ] == [(login_event_id, "country", "US", 7)]


def test_collect_metrics_writes_distribution_drift_rows(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.event_type_id is not None
        config.distribution_drift_fields = ["platform"]
        config.baseline_window_buckets = 2
        config.min_history_buckets = 2
        login_event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Login",
            description="",
            status="implemented",
        )
        stale_drift = DistributionDrift(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            event_type_id=None,
            field_name="platform",
            bucket=datetime(2026, 1, 1, 10),
            psi=0.0,
            band="stable",
            baseline_total=1,
            current_total=1,
            top_movers=[],
        )
        session.add_all([login_event, stale_drift])
        session.commit()
        config_id = str(config.id)
        login_event_id = login_event.id
        event_type_id = config.event_type_id

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String", "platform": "String"},
        count_rows=[
            (datetime(2026, 1, 1, 10), "Login", "ios", 90),
            (datetime(2026, 1, 1, 10), "Login", "android", 10),
        ],
        breakdown_count_rows=[
            (datetime(2026, 1, 1, 8), "platform", "ios", False, "Login", "ios", 50),
            (
                datetime(2026, 1, 1, 8),
                "platform",
                "android",
                False,
                "Login",
                "android",
                50,
            ),
            (datetime(2026, 1, 1, 9), "platform", "ios", False, "Login", "ios", 50),
            (
                datetime(2026, 1, 1, 9),
                "platform",
                "android",
                False,
                "Login",
                "android",
                50,
            ),
            (datetime(2026, 1, 1, 10), "platform", "ios", False, "Login", "ios", 90),
            (
                datetime(2026, 1, 1, 10),
                "platform",
                "android",
                False,
                "Login",
                "android",
                10,
            ),
        ],
    )

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (datetime(2026, 1, 1, 10), datetime(2026, 1, 1, 11), False),
    )
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: object()
    )

    def fake_generate_events(*args: object, **kwargs: object) -> GenerationResult:
        with sync_session_factory() as session:
            persisted_event = session.get(Event, login_event_id)
            assert persisted_event is not None
            return GenerationResult(
                columns_analyzed=2,
                col_meta={"event_name": {"is_json": False, "is_low": True}},
                events_by_name={"event_name=Login": persisted_event},
            )

    monkeypatch.setattr(metrics_catalog_sync, "generate_events", fake_generate_events)

    result = metrics.collect_metrics.run(config_id)

    [breakdown_call] = adapter.calls_to("get_time_bucketed_breakdown_counts_multi")
    assert breakdown_call["breakdown_columns"] == ["platform"]
    assert breakdown_call["values_limit"] is None
    assert breakdown_call["time_from"] == datetime(2026, 1, 1, 8)
    assert breakdown_call["time_to"] == datetime(2026, 1, 1, 11)
    assert result["distribution_drifts"] == 2
    assert result["significant_distribution_drifts"] == 2
    assert result["distribution_drifts_deleted"] == 1

    with sync_session_factory() as session:
        drifts = session.execute(select(DistributionDrift)).scalars().all()
        assert len(drifts) == 2
        assert {drift.event_type_id for drift in drifts} == {None, event_type_id}
        assert {drift.band for drift in drifts} == {"significant"}
        assert all(drift.field_name == "platform" for drift in drifts)
        assert all(drift.top_movers for drift in drifts)


def test_collect_metrics_rolls_back_metric_delete_when_job_fails(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.event_type_id is not None
        event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Login",
            description="",
            status="implemented",
        )
        metric = EventMetric(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            event_id=event.id,
            event_type_id=None,
            bucket=datetime(2026, 1, 1, 10),
            count=9,
        )
        job = ScanJob(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            status=ScanJobStatus.pending.value,
        )
        session.add_all([event, metric, job])
        session.commit()
        config_id = str(config.id)
        event_id = event.id
        job_id = str(job.id)

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String"},
        count_rows=[(datetime(2026, 1, 1, 10), "Login", 12)],
    )

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (datetime(2026, 1, 1, 10), datetime(2026, 1, 1, 11), False),
    )
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: object()
    )

    def fake_generate_events(*args: object, **kwargs: object) -> GenerationResult:
        with sync_session_factory() as session:
            persisted_event = session.get(Event, event_id)
            assert persisted_event is not None
            return GenerationResult(
                columns_analyzed=1,
                col_meta={"event_name": {"is_json": False, "is_low": True}},
                events_by_name={"event_name=Login": persisted_event},
            )

    def fail_upsert(*args: object, **kwargs: object) -> None:
        raise RuntimeError("upsert failed")

    monkeypatch.setattr(metrics_catalog_sync, "generate_events", fake_generate_events)
    monkeypatch.setattr(metrics_chunk_processing, "_upsert_event_metrics_rows", fail_upsert)

    with pytest.raises(RuntimeError, match="upsert failed"):
        metrics.collect_metrics.run(config_id, job_id)

    with sync_session_factory() as session:
        persisted_metric = session.execute(
            select(EventMetric).where(EventMetric.event_id == event_id)
        ).scalar_one()
        assert persisted_metric.count == 9
        persisted_job = session.get(ScanJob, uuid.UUID(job_id))
        assert persisted_job is not None
        assert persisted_job.status == ScanJobStatus.failed.value


def test_worker_lease_renewal_interval_is_below_lease_duration() -> None:
    """The supervisor renews running leases before they expire, so long replays
    never hit a broker consumer timeout or duplicate takeover while healthy."""
    from tripl.services.settings.app_settings_payload import _LIVE_WORKER_WINDOW
    from tripl.worker.supervisor import SupervisorConfig

    config = SupervisorConfig()
    assert config.heartbeat_seconds < config.lease_seconds
    # A worker is still counted as active after it misses two heartbeats.
    assert config.heartbeat_seconds * 3 <= _LIVE_WORKER_WINDOW.total_seconds()
    assert COLLECT_METRICS.time_limit > (COLLECT_METRICS.soft_time_limit)


def test_collect_metrics_uses_configured_metrics_row_limit(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        config.scan_row_limit = 17
        config.metrics_row_limit = 123
        session.commit()
        config_id = str(config.id)

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String"},
        count_rows=[],
    )

    seen_scan_limits: list[object] = []
    seen_scan_windows: list[tuple[object, object, object]] = []
    set_adapter_factory(lambda ds: adapter)

    def fake_analyze_cardinality(*args: object, **kwargs: object) -> object:
        seen_scan_limits.append(kwargs.get("row_limit"))
        seen_scan_windows.append(
            (kwargs.get("time_column"), kwargs.get("time_from"), kwargs.get("time_to"))
        )
        return object()

    monkeypatch.setattr(metrics_catalog_sync, "analyze_cardinality", fake_analyze_cardinality)
    monkeypatch.setattr(metrics, "_prepare_alert_deliveries", lambda *args, **kwargs: [])

    def fake_generate_events(*args: object, **kwargs: object) -> GenerationResult:
        return GenerationResult(
            columns_analyzed=1,
            col_meta={"event_name": {"is_json": False, "is_low": True}},
            events_by_name={},
        )

    monkeypatch.setattr(metrics_catalog_sync, "generate_events", fake_generate_events)

    result = metrics.collect_metrics.run(config_id)

    assert seen_scan_limits == [17]
    assert seen_scan_windows[0][0] == "time"
    assert seen_scan_windows[0][1] is not None
    assert seen_scan_windows[0][2] is not None
    [counts_call] = adapter.calls_to("get_time_bucketed_counts")
    assert counts_call["limit"] == 124
    assert result["scan_row_limit"] == 17
    assert result["metrics_row_limit"] == 123
    assert result["query_rows_scanned"] == 0


def test_collect_metrics_allows_query_at_exact_row_limit(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        config.metrics_row_limit = 1
        session.commit()
        config_id = str(config.id)

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String"},
        count_rows=[(datetime(2026, 1, 1, 10), "event_name=Login", 1)],
    )

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (datetime(2026, 1, 1, 10), datetime(2026, 1, 1, 11), False),
    )
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: object()
    )

    def fake_generate_events(*args: object, **kwargs: object) -> GenerationResult:
        return GenerationResult(
            columns_analyzed=1,
            col_meta={"event_name": {"is_json": False, "is_low": True}},
            events_by_name={},
        )

    monkeypatch.setattr(metrics_catalog_sync, "generate_events", fake_generate_events)

    result = metrics.collect_metrics.run(config_id)

    assert result["query_rows_scanned"] == 1
    [counts_call] = adapter.calls_to("get_time_bucketed_counts")
    assert counts_call["limit"] == 2


def test_collect_metrics_fails_when_query_exceeds_row_limit(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """A truncated read aborts the chunk AND tells the user what to change.

    The guard raises ``CollectionError`` rather than ``ValueError`` so that
    ``user_facing_error`` surfaces the curated text verbatim. As a ``ValueError``
    it fell through to the generic "Scan failed due to an internal error.", which
    left the one actionable instruction — raise ``metrics_row_limit`` — visible
    only in the worker log.
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        config.metrics_row_limit = 1
        job = ScanJob(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            status=ScanJobStatus.pending.value,
        )
        session.add(job)
        session.commit()
        config_id = str(config.id)
        job_id = str(job.id)

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String"},
        count_rows=[
            (datetime(2026, 1, 1, 10), "event_name=Login", 1),
            (datetime(2026, 1, 1, 10), "event_name=Logout", 1),
        ],
    )

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (datetime(2026, 1, 1, 10), datetime(2026, 1, 1, 11), False),
    )
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: object()
    )

    def fake_generate_events(*args: object, **kwargs: object) -> GenerationResult:
        return GenerationResult(
            columns_analyzed=1,
            col_meta={"event_name": {"is_json": False, "is_low": True}},
            events_by_name={},
        )

    monkeypatch.setattr(metrics_catalog_sync, "generate_events", fake_generate_events)

    with pytest.raises(
        CollectionError, match="Metrics query reached configured row limit"
    ) as excinfo:
        metrics.collect_metrics.run(config_id, job_id)

    [counts_call] = adapter.calls_to("get_time_bucketed_counts")
    assert counts_call["limit"] == 2

    # The curated message survives the sanitiser instead of being genericised —
    # carrying the prefix the UI matches on, which the sanitiser adds so this
    # raise site does not have to remember it. Without the prefix
    # the text reached the browser intact and was discarded there instead, which
    # is the same outcome an earlier fix addressed one layer further down.
    assert user_facing_error(excinfo.value) == f"Scan failed: {excinfo.value}"

    # ...and that is exactly what the user reads off the failed job.
    with sync_session_factory() as session:
        persisted_job = session.get(ScanJob, uuid.UUID(job_id))
    assert persisted_job is not None
    assert persisted_job.status == ScanJobStatus.failed.value
    assert persisted_job.error_message is not None
    assert "Metrics query reached configured row limit (1)" in persisted_job.error_message
    assert "increase metrics_row_limit" in persisted_job.error_message
    assert persisted_job.error_message != "Scan failed due to an internal error."


def test_collect_metrics_applies_the_ingestion_settling_allowance(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """The scan orchestrator owns the settling policy: both anomaly recalculation
    entrypoints must receive it, or the newest bucket is scored while the
    warehouse is still filling it."""
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.event_type_id is not None
        event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Login",
            description="",
            status="implemented",
        )
        session.add(event)
        session.commit()
        config_id = str(config.id)
        event_id = event.id

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String"},
        count_rows=[(datetime(2026, 1, 1, 10), "Login", 12)],
    )

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (datetime(2026, 1, 1, 10), datetime(2026, 1, 1, 11), False),
    )
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: object()
    )

    def fake_generate_events(*args: object, **kwargs: object) -> GenerationResult:
        with sync_session_factory() as session:
            persisted_event = session.get(Event, event_id)
            assert persisted_event is not None
            return GenerationResult(
                columns_analyzed=1,
                col_meta={"event_name": {"is_json": False, "is_low": True}},
                events_by_name={"event_name=Login": persisted_event},
            )

    monkeypatch.setattr(metrics_catalog_sync, "generate_events", fake_generate_events)

    seen: dict[str, object] = {}

    def capture(name: str) -> object:
        def _recalculate(*args: object, **kwargs: object) -> int:
            seen[name] = kwargs.get("settling_delay")
            return 0

        return _recalculate

    monkeypatch.setattr(metrics, "_recalculate_metric_anomalies", capture("anomalies"))
    monkeypatch.setattr(metrics, "_recalculate_metric_breakdown_anomalies", capture("breakdown"))

    metrics.collect_metrics.run(config_id)

    assert DEFAULT_SETTLING.total_seconds() > 0
    assert seen == {
        "anomalies": DEFAULT_SETTLING,
        "breakdown": DEFAULT_SETTLING,
    }


def test_collect_metrics_uses_the_projects_configured_settling_allowance(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """The orchestrator must hand BOTH recalculation entrypoints the project's
    own allowance, not the module constant."""
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.event_type_id is not None
        event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Login",
            description="",
            status="implemented",
        )
        session.add(event)
        session.add(
            ProjectAnomalySettings(
                project_id=config.project_id,
                anomaly_detection_enabled=True,
                anomaly_ingestion_settling_minutes=15,
            )
        )
        session.commit()
        config_id = str(config.id)
        event_id = event.id

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String"},
        count_rows=[(datetime(2026, 1, 1, 10), "Login", 12)],
    )

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (datetime(2026, 1, 1, 10), datetime(2026, 1, 1, 11), False),
    )
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: object()
    )

    def fake_generate_events(*args: object, **kwargs: object) -> GenerationResult:
        with sync_session_factory() as session:
            persisted_event = session.get(Event, event_id)
            assert persisted_event is not None
            return GenerationResult(
                columns_analyzed=1,
                col_meta={"event_name": {"is_json": False, "is_low": True}},
                events_by_name={"event_name=Login": persisted_event},
            )

    monkeypatch.setattr(metrics_catalog_sync, "generate_events", fake_generate_events)

    seen: dict[str, object] = {}

    def capture(name: str) -> object:
        def _recalculate(*args: object, **kwargs: object) -> int:
            seen[name] = kwargs.get("settling_delay")
            return 0

        return _recalculate

    monkeypatch.setattr(metrics, "_recalculate_metric_anomalies", capture("anomalies"))
    monkeypatch.setattr(metrics, "_recalculate_metric_breakdown_anomalies", capture("breakdown"))

    metrics.collect_metrics.run(config_id)

    assert seen == {
        "anomalies": timedelta(minutes=15),
        "breakdown": timedelta(minutes=15),
    }
