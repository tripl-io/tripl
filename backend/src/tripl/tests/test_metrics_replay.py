"""A metrics replay: window chunks, resume, the scan snapshot it uses and the rows it clears."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from _pytest.monkeypatch import MonkeyPatch
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.registry import set_adapter_factory
from tripl.core.analyzers.event_generator import GenerationResult
from tripl.jobs.catalog import COLLECT_METRICS
from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_metric import EventMetric
from tripl.models.field_definition import FieldDefinition
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.services.scans.source_freshness import load_settling_delay
from tripl.tests._fake_warehouse import FakeWarehouse
from tripl.tests._metrics_world import _create_scan_config
from tripl.tests._metrics_world import source_never_late as source_never_late
from tripl.worker.tasks.metrics import catalog_sync as metrics_catalog_sync
from tripl.worker.tasks.metrics import tasks as metrics


def test_iter_window_chunks_splits_by_interval() -> None:
    from tripl.core.metrics.windows import iter_window_chunks

    start = datetime(2026, 1, 1, 8)
    end = datetime(2026, 1, 1, 11)
    hour = timedelta(hours=1)

    # No chunk code → single whole-window pass (legacy behavior).
    assert iter_window_chunks(start, end, interval_delta=hour, chunk_interval_code=None) == [
        (start, end)
    ]

    # chunk == interval → one bucket per chunk.
    assert iter_window_chunks(start, end, interval_delta=hour, chunk_interval_code="1h") == [
        (datetime(2026, 1, 1, 8), datetime(2026, 1, 1, 9)),
        (datetime(2026, 1, 1, 9), datetime(2026, 1, 1, 10)),
        (datetime(2026, 1, 1, 10), datetime(2026, 1, 1, 11)),
    ]

    # chunk coarser than interval → many buckets per chunk, trailing chunk clipped.
    assert iter_window_chunks(
        datetime(2026, 1, 1, 0),
        datetime(2026, 1, 2, 5),
        interval_delta=hour,
        chunk_interval_code="1d",
    ) == [
        (datetime(2026, 1, 1, 0), datetime(2026, 1, 2, 0)),
        (datetime(2026, 1, 2, 0), datetime(2026, 1, 2, 5)),
    ]

    # chunk finer than interval is clamped to one bucket (never below a bucket).
    assert iter_window_chunks(
        start,
        datetime(2026, 1, 1, 10),
        interval_delta=hour,
        chunk_interval_code="15m",
    ) == [
        (datetime(2026, 1, 1, 8), datetime(2026, 1, 1, 9)),
        (datetime(2026, 1, 1, 9), datetime(2026, 1, 1, 10)),
    ]


def test_collect_metrics_uses_replay_safe_time_limit() -> None:
    assert metrics.collect_metrics.soft_time_limit == COLLECT_METRICS.soft_time_limit
    assert metrics.collect_metrics.time_limit == COLLECT_METRICS.time_limit


class _ProgressWatchingWarehouse(FakeWarehouse):
    """Reads the job's stored progress each time a chunk is queried."""

    def __init__(self, sessions: sessionmaker[Session], job_id: str, **warehouse: Any) -> None:
        super().__init__(**warehouse)
        self._sessions = sessions
        self._job_id = uuid.UUID(job_id)
        self.progress_summaries: list[dict[str, object] | None] = []

    def get_time_bucketed_counts(self, *args: Any, **kwargs: Any) -> Any:
        with self._sessions() as session:
            job = session.get(ScanJob, self._job_id)
            assert job is not None
            self.progress_summaries.append(job.result_summary)
        return super().get_time_bucketed_counts(*args, **kwargs)

    @property
    def windows(self) -> list[tuple[datetime, datetime]]:
        return [
            (call["time_from"], call["time_to"])
            for call in self.calls_to("get_time_bucketed_counts")
        ]


def test_collect_metrics_splits_replay_into_interval_chunks(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.event_type_id is not None
        # 1h chunk over a 1h interval → exactly one bucket per warehouse query.
        config.replay_chunk_interval = "1h"
        job = ScanJob(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            status=ScanJobStatus.pending.value,
        )
        session.add(job)
        session.add(
            FieldDefinition(
                id=uuid.uuid4(),
                event_type_id=config.event_type_id,
                name="event_name",
                display_name="Event name",
                field_type="string",
                is_required=False,
                description="",
            )
        )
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
        job_id = str(job.id)
        login_event_id = login_event.id
        event_type_id = config.event_type_id

    adapter = _ProgressWatchingWarehouse(
        sync_session_factory,
        job_id,
        columns={"time": "DateTime", "event_name": "String"},
        count_rows=[
            (datetime(2026, 1, 1, 8), "Login", 8),
            (datetime(2026, 1, 1, 9), "Login", 9),
            (datetime(2026, 1, 1, 10), "Login", 10),
        ],
    )

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (datetime(2026, 1, 1, 8), datetime(2026, 1, 1, 11), True),
    )
    monkeypatch.setattr(
        metrics_catalog_sync,
        "analyze_cardinality",
        lambda *args, **kwargs: pytest.fail("replay must not run cardinality analysis"),
    )
    monkeypatch.setattr(
        metrics_catalog_sync,
        "generate_events",
        lambda *args, **kwargs: pytest.fail("replay must not sync catalog events"),
    )

    result = metrics.collect_metrics.run(config_id, job_id)

    # One bounded warehouse query per 1-hour sub-window, not one giant query.
    assert adapter.windows == [
        (datetime(2026, 1, 1, 8), datetime(2026, 1, 1, 9)),
        (datetime(2026, 1, 1, 9), datetime(2026, 1, 1, 10)),
        (datetime(2026, 1, 1, 10), datetime(2026, 1, 1, 11)),
    ]
    assert result["mode"] == "metrics_replay"
    assert result["catalog_sync_skipped"] is True
    assert result["event_metrics"] == 3
    assert result["type_metrics"] == 3
    assert result["replay_chunks_total"] == 3
    assert result["replay_chunks_completed"] == 3
    assert result["replay_progress_percent"] == 100.0
    assert result["replay_progress_phase"] == "completed"

    completed_chunks = [
        summary and summary["replay_chunks_completed"] for summary in adapter.progress_summaries
    ]
    current_chunks = [
        summary and summary["replay_current_chunk_index"] for summary in adapter.progress_summaries
    ]
    assert completed_chunks == [
        0,
        1,
        2,
    ]
    assert current_chunks == [
        1,
        2,
        3,
    ]

    with sync_session_factory() as session:
        completed_job = session.get(ScanJob, uuid.UUID(job_id))
        assert completed_job is not None
        assert completed_job.result_summary is not None
        assert completed_job.result_summary["replay_chunks_total"] == 3
        assert completed_job.result_summary["replay_chunks_completed"] == 3
        assert completed_job.result_summary["replay_progress_phase"] == "completed"

        login_metrics = (
            session.execute(
                select(EventMetric)
                .where(EventMetric.event_id == login_event_id)
                .order_by(EventMetric.bucket)
            )
            .scalars()
            .all()
        )
        assert [m.bucket for m in login_metrics] == [
            datetime(2026, 1, 1, 8, tzinfo=UTC),
            datetime(2026, 1, 1, 9, tzinfo=UTC),
            datetime(2026, 1, 1, 10, tzinfo=UTC),
        ]
        assert [m.count for m in login_metrics] == [8, 9, 10]
        type_metrics = (
            session.execute(select(EventMetric).where(EventMetric.event_type_id == event_type_id))
            .scalars()
            .all()
        )
        assert len(type_metrics) == 3


def test_collect_metrics_resumes_running_replay_from_completed_chunks(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.event_type_id is not None
        config.replay_chunk_interval = "1h"
        time_from = datetime(2026, 1, 1, 8)
        time_to = datetime(2026, 1, 1, 11)
        job = ScanJob(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            status=ScanJobStatus.running.value,
            result_summary=metrics._build_replay_progress_summary(
                time_from_dt=time_from,
                time_to_dt=time_to,
                replay_chunk_interval="1h",
                total_chunks=3,
                completed_chunks=1,
                phase="collecting",
            ),
        )
        session.add(job)
        session.add(
            FieldDefinition(
                id=uuid.uuid4(),
                event_type_id=config.event_type_id,
                name="event_name",
                display_name="Event name",
                field_type="string",
                is_required=False,
                description="",
            )
        )
        login_event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Login",
            description="",
            status="implemented",
        )
        session.add(login_event)
        session.add_all(
            [
                EventMetric(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    event_id=login_event.id,
                    event_type_id=None,
                    bucket=datetime(2026, 1, 1, 8),
                    count=8,
                ),
                EventMetric(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    event_id=None,
                    event_type_id=config.event_type_id,
                    bucket=datetime(2026, 1, 1, 8),
                    count=8,
                ),
            ]
        )
        session.commit()
        config_id = str(config.id)
        job_id = str(job.id)
        login_event_id = login_event.id

    adapter = _ProgressWatchingWarehouse(
        sync_session_factory,
        job_id,
        columns={"time": "DateTime", "event_name": "String"},
        count_rows=[
            (datetime(2026, 1, 1, 8), "Login", 8),
            (datetime(2026, 1, 1, 9), "Login", 9),
            (datetime(2026, 1, 1, 10), "Login", 10),
        ],
    )

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (time_from, time_to, True),
    )
    monkeypatch.setattr(
        metrics_catalog_sync,
        "analyze_cardinality",
        lambda *args, **kwargs: pytest.fail("replay must not run cardinality analysis"),
    )
    monkeypatch.setattr(
        metrics_catalog_sync,
        "generate_events",
        lambda *args, **kwargs: pytest.fail("replay must not sync catalog events"),
    )

    result = metrics.collect_metrics.run(config_id, job_id)

    assert adapter.windows == [
        (datetime(2026, 1, 1, 9), datetime(2026, 1, 1, 10)),
        (datetime(2026, 1, 1, 10), datetime(2026, 1, 1, 11)),
    ]
    completed_chunks = [
        summary and summary["replay_chunks_completed"] for summary in adapter.progress_summaries
    ]
    current_chunks = [
        summary and summary["replay_current_chunk_index"] for summary in adapter.progress_summaries
    ]
    assert completed_chunks == [1, 2]
    assert current_chunks == [2, 3]
    assert result["event_metrics"] == 2
    assert result["type_metrics"] == 2
    assert result["query_rows_scanned"] == 2
    assert result["replay_chunks_completed"] == 3
    assert result["replay_progress_phase"] == "completed"

    with sync_session_factory() as session:
        login_metrics = (
            session.execute(
                select(EventMetric)
                .where(EventMetric.event_id == login_event_id)
                .order_by(EventMetric.bucket)
            )
            .scalars()
            .all()
        )
        assert [(m.bucket, m.count) for m in login_metrics] == [
            (datetime(2026, 1, 1, 8, tzinfo=UTC), 8),
            (datetime(2026, 1, 1, 9, tzinfo=UTC), 9),
            (datetime(2026, 1, 1, 10, tzinfo=UTC), 10),
        ]


def test_replay_does_not_drop_unmatched_metric_rows(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.event_type_id is not None

        fd_event_name = FieldDefinition(
            id=uuid.uuid4(),
            event_type_id=config.event_type_id,
            name="event_name",
            display_name="Event name",
            field_type="string",
            is_required=False,
            description="",
        )
        session.add(fd_event_name)

        login_event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Login",
            source_name="event_name=Login",
            description="",
            status="implemented",
        )
        stale_event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Legacy",
            source_name="event_name=Legacy",
            description="",
            status="implemented",
        )
        session.add_all([login_event, stale_event])
        session.flush()
        session.add_all(
            [
                EventFieldValue(
                    id=uuid.uuid4(),
                    event_id=login_event.id,
                    field_definition_id=fd_event_name.id,
                    value="Login",
                ),
                EventMetric(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    event_id=stale_event.id,
                    event_type_id=None,
                    bucket=datetime(2026, 1, 1, 8),
                    count=99,
                ),
            ]
        )
        session.commit()
        config_id = str(config.id)
        login_event_id = login_event.id
        stale_event_id = stale_event.id

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String"},
        count_rows=[(datetime(2026, 1, 1, 8), "Login", 3)],
    )

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (datetime(2026, 1, 1, 8), datetime(2026, 1, 1, 9), True),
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

    assert result["mode"] == "metrics_replay"
    assert result["event_metrics"] == 1

    with sync_session_factory() as session:
        login_metric = session.execute(
            select(EventMetric).where(EventMetric.event_id == login_event_id)
        ).scalar_one()
        assert login_metric.count == 3

        stale_metric = session.execute(
            select(EventMetric).where(EventMetric.event_id == stale_event_id)
        ).scalar_one_or_none()
        assert stale_metric is not None
        assert stale_metric.count == 99


def test_replay_uses_latest_scan_snapshot(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.event_type_id is not None

        fd_event_name = FieldDefinition(
            id=uuid.uuid4(),
            event_type_id=config.event_type_id,
            name="event_name",
            display_name="Event name",
            field_type="string",
            is_required=False,
            description="",
        )
        fd_user_id = FieldDefinition(
            id=uuid.uuid4(),
            event_type_id=config.event_type_id,
            name="user_id",
            display_name="User ID",
            field_type="string",
            is_required=False,
            description="",
        )
        session.add_all([fd_event_name, fd_user_id])

        event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Login | user_id=${user_id}",
            source_name="event_name=Login | user_id=${user_id}",
            description="",
            status="implemented",
        )
        session.add(event)
        session.flush()
        session.add_all(
            [
                EventFieldValue(
                    id=uuid.uuid4(),
                    event_id=event.id,
                    field_definition_id=fd_event_name.id,
                    value="Login",
                ),
                EventFieldValue(
                    id=uuid.uuid4(),
                    event_id=event.id,
                    field_definition_id=fd_user_id.id,
                    value="${user_id}",
                ),
            ]
        )

        snapshot = {
            "version": 1,
            "single_result": {
                "columns_analyzed": 2,
                "details": [],
                "event_type_id": str(config.event_type_id),
                "branch_id": str(event.branch_id) if event.branch_id is not None else None,
                "col_meta": {
                    "event_name": {"is_json": False, "is_low": True},
                    "user_id": {
                        "is_json": False,
                        "is_low": False,
                        "template": "${user_id}",
                    },
                },
            },
        }

        session.add(
            ScanJob(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                status=ScanJobStatus.completed.value,
                completed_at=datetime.now(UTC),
                result_summary={"generation_snapshot": snapshot},
            )
        )
        session.commit()
        config_id = str(config.id)
        event_id = event.id
        user_field_value_id = fd_user_id.id

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String", "user_id": "String"},
        count_rows=[(datetime(2026, 1, 1, 8), "Login", "u2", 3)],
    )

    with sync_session_factory() as session:
        current_event = session.get(Event, event_id)
        assert current_event is not None
        current_field = session.execute(
            select(EventFieldValue).where(
                EventFieldValue.field_definition_id == user_field_value_id
            )
        ).scalar_one_or_none()
        assert current_field is not None
        current_field.value = "u999"
        session.commit()

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (datetime(2026, 1, 1, 8), datetime(2026, 1, 1, 9), True),
    )

    result = metrics.collect_metrics.run(config_id)
    assert result["mode"] == "metrics_replay"

    with sync_session_factory() as session:
        metric = session.execute(
            select(EventMetric).where(EventMetric.event_id == event_id)
        ).scalar_one()
        assert metric.count == 3


def test_replay_clears_empty_chunk(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.event_type_id is not None

        fd_event_name = FieldDefinition(
            id=uuid.uuid4(),
            event_type_id=config.event_type_id,
            name="event_name",
            display_name="Event name",
            field_type="string",
            is_required=False,
            description="",
        )
        session.add(fd_event_name)

        stale_event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Legacy",
            source_name="event_name=Legacy",
            description="",
            status="implemented",
        )
        session.add(stale_event)
        session.flush()
        session.add(
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                event_id=stale_event.id,
                event_type_id=None,
                bucket=datetime(2026, 1, 1, 8),
                count=99,
            )
        )
        session.commit()
        config_id = str(config.id)
        stale_event_id = stale_event.id

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String"},
        count_rows=[],
    )

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (datetime(2026, 1, 1, 8), datetime(2026, 1, 1, 9), True),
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

    assert result["mode"] == "metrics_replay"
    assert result["metrics_deleted"] == 1

    with sync_session_factory() as session:
        stale_metric = session.execute(
            select(EventMetric).where(EventMetric.event_id == stale_event_id)
        ).scalar_one_or_none()
        assert stale_metric is None


def test_metrics_replay_scores_its_window_without_the_settling_allowance(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """A replay must be handed NO settling allowance.

    The allowance withholds the head of the evaluated window from emission, but
    ``_replace_scope_anomalies`` first DELETES all of [start, end) and then
    reinserts only up to the emission end — so on a replay of already-settled
    history the withheld buckets simply lose the anomalies they carried, and no
    later scheduled run restores them (its trailing window starts at the live
    clock, past the replayed range).
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        session.add(
            ProjectAnomalySettings(
                project_id=config.project_id,
                anomaly_detection_enabled=True,
                anomaly_ingestion_settling_minutes=15,
            )
        )
        session.commit()
        config_id = str(config.id)
        project_id = config.project_id

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String"},
        count_rows=[],
    )

    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (datetime(2026, 8, 1, 10), datetime(2026, 8, 1, 18), True),
    )
    monkeypatch.setattr(
        metrics_catalog_sync,
        "analyze_cardinality",
        lambda *args, **kwargs: pytest.fail("replay must not run cardinality analysis"),
    )
    monkeypatch.setattr(
        metrics_catalog_sync,
        "generate_events",
        lambda *args, **kwargs: pytest.fail("replay must not sync catalog events"),
    )

    seen: dict[str, object] = {}

    def capture(name: str) -> object:
        def _recalculate(*args: object, **kwargs: object) -> int:
            seen[name] = kwargs.get("settling_delay")
            return 0

        return _recalculate

    monkeypatch.setattr(metrics, "_recalculate_metric_anomalies", capture("anomalies"))
    monkeypatch.setattr(metrics, "_recalculate_metric_breakdown_anomalies", capture("breakdown"))

    metrics.collect_metrics.run(config_id)

    with sync_session_factory() as session:
        # The project's own allowance is non-zero, so nothing but the replay
        # branch can produce the zero below.
        assert load_settling_delay(session, project_id) == timedelta(minutes=15)
    assert seen == {"anomalies": timedelta(0), "breakdown": timedelta(0)}
    assert seen["anomalies"] == metrics.NO_INGESTION_SETTLING
