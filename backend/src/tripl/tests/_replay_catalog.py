"""A scan replayed against the live catalog."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.base import ColumnInfo
from tripl.core.adapters.registry import set_adapter_factory
from tripl.core.analyzers.event_generator import GenerationResult
from tripl.core.analyzers.event_plan import render_default_event_name
from tripl.models.data_source import DataSource
from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.worker.db import set_worker_session_factory
from tripl.worker.tasks.metrics import tasks as metrics
from tripl.worker.tasks.scan import _serialize_generation_snapshot

_BUCKET = datetime(2026, 1, 1, 8)
_SCANNED_AT = datetime(2025, 12, 1, tzinfo=UTC)
_LOW: dict[str, object] = {"is_json": False, "is_low": True}
_USER_TEMPLATE: dict[str, object] = {
    "is_json": False,
    "is_low": False,
    "template": "${user_id}",
}
_TEMPLATED = {"event_name": _LOW, "user_id": _USER_TEMPLATE}


class _Adapter:
    """Returns the rows it was given, laid out as ``(bucket, event_name, user_id[, kind], n)``."""

    def __init__(self, columns: list[str], rows: list[tuple[object, ...]]) -> None:
        self._columns = columns
        self._rows = rows

    def test_connection(self) -> bool:
        return True

    def get_columns(self, base_query: str) -> list[ColumnInfo]:
        return [
            ColumnInfo("time", "DateTime"),
            *(ColumnInfo(name, "String") for name in self._columns),
        ]

    def get_time_bucketed_counts(
        self, *args: object, **kwargs: object
    ) -> tuple[list[str], list[str], list[tuple[object, ...]]]:
        return self._columns, [], self._rows

    def close(self) -> None:
        return None


def _identity(event_name: str, user_id: str | None) -> str:
    segments = [("event_name", event_name)]
    if user_id is not None:
        segments.append(("user_id", user_id))
    return render_default_event_name(segments)


def _add_event_type(session: Session, project_id: uuid.UUID, name: str) -> EventType:
    event_type = EventType(
        id=uuid.uuid4(), project_id=project_id, name=name, display_name=name, description=""
    )
    session.add(event_type)
    session.flush()
    session.add_all(
        FieldDefinition(
            id=uuid.uuid4(),
            event_type_id=event_type.id,
            name=column,
            display_name=column,
            field_type="string",
            order=order,
        )
        for order, column in enumerate(("event_name", "user_id"))
    )
    session.flush()
    return event_type


def _add_event(
    session: Session, event_type: EventType, event_name: str, user_id: str | None
) -> Event:
    identity = _identity(event_name, user_id)
    event = Event(
        id=uuid.uuid4(),
        project_id=event_type.project_id,
        event_type_id=event_type.id,
        name=identity,
        source_name=identity,
        description="",
        status="implemented",
    )
    session.add(event)
    session.flush()
    fields = {
        fd.name: fd.id
        for fd in session.scalars(
            select(FieldDefinition).where(FieldDefinition.event_type_id == event_type.id)
        )
    }
    session.add_all(
        EventFieldValue(
            id=uuid.uuid4(), event_id=event.id, field_definition_id=fields[column], value=value
        )
        for column, value in (("event_name", event_name), ("user_id", user_id))
        if value is not None
    )
    session.flush()
    return event


def _seed_config(session: Session, *, grouped: bool) -> tuple[ScanConfig, EventType]:
    project = Project(
        id=uuid.uuid4(), name="Replay", slug=f"replay-{uuid.uuid4().hex[:8]}", description=""
    )
    source = DataSource(
        id=uuid.uuid4(),
        name=f"DS {uuid.uuid4().hex[:8]}",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    session.add_all([project, source])
    session.flush()
    event_type = _add_event_type(session, project.id, "pv")
    config = ScanConfig(
        id=uuid.uuid4(),
        project_id=project.id,
        data_source_id=source.id,
        event_type_id=None if grouped else event_type.id,
        event_type_column="kind" if grouped else None,
        name="Hourly",
        base_query="SELECT * FROM events",
        time_column="time",
        cardinality_threshold=100,
        interval="1h",
    )
    session.add(config)
    session.flush()
    return config, event_type


def _add_job(
    session: Session,
    config: ScanConfig,
    summary: dict[str, object],
    *,
    completed_at: datetime = _SCANNED_AT,
) -> None:
    session.add(
        ScanJob(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            status=ScanJobStatus.completed.value,
            completed_at=completed_at,
            result_summary=summary,
        )
    )
    session.commit()


def _snapshot(
    event_type: EventType,
    col_meta: dict[str, dict[str, object]],
    events: list[Event],
    *,
    grouped: bool = False,
) -> dict[str, object]:
    result = GenerationResult(
        event_type_id=event_type.id,
        col_meta=col_meta,
        events_by_name={event.source_name or event.name: event for event in events},
    )
    if grouped:
        return _serialize_generation_snapshot(
            GenerationResult(), group_results={event_type.name: result}
        )
    return _serialize_generation_snapshot(result)


def _replay(
    factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    config: ScanConfig,
    adapter: _Adapter,
) -> None:
    set_worker_session_factory(factory)
    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (_BUCKET, _BUCKET + timedelta(hours=1), True),
    )
    assert metrics.collect_metrics.run(str(config.id))["mode"] == "metrics_replay"
