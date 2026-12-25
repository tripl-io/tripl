"""A metrics replay reads its events from the live catalog.

The last manual scan contributes only how it named each column. Whatever was
added, archived or deleted since that scan has to show in the replayed series,
the coverage and the unplanned inbox.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.base import ColumnInfo
from tripl.core.analyzers.event_generator import GenerationResult
from tripl.core.analyzers.event_plan import render_default_event_name
from tripl.models import Base
from tripl.models.coverage_metric import CoverageMetric
from tripl.models.data_source import DataSource
from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_metric import EventMetric
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.models.shadow_event_candidate import ShadowEventCandidate
from tripl.worker.tasks.metrics import tasks as metrics
from tripl.worker.tasks.metrics.generation import _load_existing_generation_results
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
_LITERAL = {"event_name": _LOW, "user_id": _LOW}


@pytest.fixture
def session_factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'replay_live_catalog.db'}")
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
        Base.metadata.drop_all(engine)
    finally:
        engine.dispose()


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
    monkeypatch.setattr(metrics, "_get_sync_session", factory)
    monkeypatch.setattr(metrics, "_build_adapter", lambda ds: adapter)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (_BUCKET, _BUCKET + timedelta(hours=1), True),
    )
    assert metrics.collect_metrics.run(str(config.id))["mode"] == "metrics_replay"


@dataclass(frozen=True)
class _Case:
    snapshot: dict[str, dict[str, object]]
    scanned: list[tuple[str, str | None]]
    added: list[tuple[str, str | None]] = field(default_factory=list)
    # Warehouse row -> the catalog event it belongs to.
    rows: dict[tuple[str, str], tuple[str, str | None]] = field(default_factory=dict)


_CASES = {
    "event added under the same naming": _Case(
        snapshot=_TEMPLATED,
        scanned=[("Login", "${user_id}")],
        added=[("Signup", "${user_id}")],
        rows={
            ("Login", "u1"): ("Login", "${user_id}"),
            ("Signup", "u1"): ("Signup", "${user_id}"),
        },
    ),
    "column went from literal to templated": _Case(
        snapshot=_LITERAL,
        scanned=[("Login", "u1")],
        added=[("Login", "${user_id}")],
        rows={("Login", "u1"): ("Login", "u1"), ("Login", "u2"): ("Login", "${user_id}")},
    ),
    "column went from templated to literal": _Case(
        snapshot=_TEMPLATED,
        scanned=[("Login", "${user_id}")],
        added=[("Signup", "u7")],
        rows={("Login", "u1"): ("Login", "${user_id}"), ("Signup", "u7"): ("Signup", "u7")},
    ),
    "column joined the plan after the scan": _Case(
        snapshot={"event_name": _LOW},
        scanned=[("Login", None)],
        added=[("Signup", "${user_id}")],
        rows={("Login", "u1"): ("Login", None), ("Signup", "u1"): ("Signup", "${user_id}")},
    ),
    "scan template the catalog no longer holds": _Case(
        snapshot=_TEMPLATED,
        scanned=[("Login", "${user_id}")],
        added=[("Signup", "${other}")],
        rows={("Login", "u1"): ("Login", "${user_id}")},
    ),
}


@pytest.mark.parametrize("case", _CASES.values(), ids=_CASES.keys())
def test_replay_matches_every_event_the_catalog_holds(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, case: _Case
) -> None:
    with session_factory() as session:
        config, event_type = _seed_config(session, grouped=False)
        scanned = [_add_event(session, event_type, *spec) for spec in case.scanned]
        _add_job(
            session,
            config,
            {"generation_snapshot": _snapshot(event_type, case.snapshot, scanned)},
        )
        for spec in case.added:
            _add_event(session, event_type, *spec)
        session.commit()

    rows = [(_BUCKET, *row, 3) for row in case.rows]
    _replay(session_factory, monkeypatch, config, _Adapter(["event_name", "user_id"], rows))

    with session_factory() as session:
        counted = {
            name: count
            for name, count in session.execute(
                select(Event.source_name, EventMetric.count).join(
                    Event, Event.id == EventMetric.event_id
                )
            )
        }
        assert counted == {_identity(*spec): 3 for spec in case.rows.values()}
        assert session.scalars(select(ShadowEventCandidate)).all() == []
        coverage = session.scalars(select(CoverageMetric)).one()
        assert coverage.matched_count == coverage.total_count == 3 * len(rows)


class _BreakdownAdapter(_Adapter):
    """Also answers the breakdown statement, with ``user_id`` as the broken-down column."""

    def get_time_bucketed_breakdown_counts_multi(
        self, *args: object, **kwargs: object
    ) -> tuple[list[str], list[str], list[tuple[object, ...]]]:
        return (
            self._columns,
            [],
            [
                (bucket, "user_id", user, False, name, user, n)
                for bucket, name, user, n in self._rows
            ],
        )


@pytest.mark.parametrize("case", _CASES.values(), ids=_CASES.keys())
def test_replay_breakdowns_match_the_same_events_as_the_totals(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, case: _Case
) -> None:
    with session_factory() as session:
        config, event_type = _seed_config(session, grouped=False)
        config.metric_breakdown_columns = ["user_id"]
        scanned = [_add_event(session, event_type, *spec) for spec in case.scanned]
        _add_job(
            session,
            config,
            {"generation_snapshot": _snapshot(event_type, case.snapshot, scanned)},
        )
        for spec in case.added:
            _add_event(session, event_type, *spec)
        session.commit()

    rows = [(_BUCKET, *row, 3) for row in case.rows]
    adapter = _BreakdownAdapter(["event_name", "user_id"], rows)
    _replay(session_factory, monkeypatch, config, adapter)

    with session_factory() as session:
        stored = session.execute(
            select(Event.source_name, EventMetricBreakdown.breakdown_value).join(
                Event, Event.id == EventMetricBreakdown.event_id
            )
        )
        assert {(name, value) for name, value in stored} == {
            (_identity(*spec), user) for (_name, user), spec in case.rows.items()
        }


def test_replay_collects_a_group_the_last_scan_never_saw(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    with session_factory() as session:
        config, page_view = _seed_config(session, grouped=True)
        login = _add_event(session, page_view, "Login", "${user_id}")
        _add_job(
            session,
            config,
            {"generation_snapshot": _snapshot(page_view, _TEMPLATED, [login], grouped=True)},
        )
        purchase = _add_event_type(session, config.project_id, "purchase")
        paid = _add_event(session, purchase, "Paid", "${user_id}")
        session.commit()

    _replay(
        session_factory,
        monkeypatch,
        config,
        _Adapter(
            ["event_name", "user_id", "kind"],
            [(_BUCKET, "Login", "u1", "pv", 3), (_BUCKET, "Paid", "u1", "purchase", 5)],
        ),
    )

    with session_factory() as session:
        stored = session.scalars(select(EventMetric)).all()
        assert {m.event_id: m.count for m in stored if m.event_id} == {login.id: 3, paid.id: 5}
        assert {m.event_type_id: m.count for m in stored if m.event_type_id} == {
            page_view.id: 3,
            purchase.id: 5,
        }
        assert session.scalars(select(ShadowEventCandidate)).all() == []


@pytest.mark.parametrize("gone", ["archived", "deleted", "replaced"])
def test_replay_follows_what_happened_to_a_scanned_event(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, gone: str
) -> None:
    """A snapshot never makes a retired event collect, nor names a missing row."""
    with session_factory() as session:
        config, event_type = _seed_config(session, grouped=False)
        login = _add_event(session, event_type, "Login", "${user_id}")
        _add_job(
            session,
            config,
            {"generation_snapshot": _snapshot(event_type, _TEMPLATED, [login])},
        )
        successor: Event | None = None
        if gone == "archived":
            login.status = "archived"
        else:
            session.delete(login)
            session.flush()
        if gone == "replaced":
            successor = _add_event(session, event_type, "Login", "${user_id}")
        session.commit()

    _replay(
        session_factory,
        monkeypatch,
        config,
        _Adapter(["event_name", "user_id"], [(_BUCKET, "Login", "u1", 3)]),
    )

    with session_factory() as session:
        event_ids = set(
            session.scalars(select(EventMetric.event_id).where(EventMetric.event_id.is_not(None)))
        )
        assert event_ids == ({successor.id} if successor else set())
        # Only a deleted event is unplanned; an archived one was put away.
        unplanned = session.scalars(select(ShadowEventCandidate.event_name)).all()
        assert unplanned == ([_identity("Login", "${user_id}")] if gone == "deleted" else [])


def test_the_scan_naming_survives_later_jobs_and_unreadable_snapshots(
    session_factory: sessionmaker[Session],
) -> None:
    """Collections store no snapshot and a newer format is skipped, not trusted.

    More of them than the lookup reads at once, so the filter is what finds the
    scan and not the walk over the rows it returned.
    """
    with session_factory() as session:
        config, event_type = _seed_config(session, grouped=False)
        _add_job(session, config, {"generation_snapshot": _snapshot(event_type, _TEMPLATED, [])})
        for hours in range(1, 7):
            _add_job(
                session,
                config,
                {"mode": "metrics_collection"},
                completed_at=_SCANNED_AT + timedelta(hours=hours),
            )
        _add_job(
            session,
            config,
            {"generation_snapshot": {"version": 2}},
            completed_at=_SCANNED_AT + timedelta(hours=7),
        )

        _groups, single_result = _load_existing_generation_results(
            session,
            config=config,
            columns=[ColumnInfo("event_name", "String"), ColumnInfo("user_id", "String")],
        )

        assert single_result is not None
        assert single_result.col_meta["user_id"] == _USER_TEMPLATE


def test_columns_without_a_snapshot_are_named_in_the_order_the_scan_uses(
    session_factory: sessionmaker[Session],
) -> None:
    """The default name puts JSON columns after the regular ones."""
    with session_factory() as session:
        config, _event_type = _seed_config(session, grouped=False)
        _groups, single_result = _load_existing_generation_results(
            session,
            config=config,
            columns=[ColumnInfo("event_name", "JSON"), ColumnInfo("user_id", "String")],
        )

        assert single_result is not None
        assert list(single_result.col_meta) == ["user_id", "event_name"]
