"""A grouped replay queries and samples only for the event types its scan produces."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.base import ColumnInfo
from tripl.core.analyzers.event_generator import GenerationResult
from tripl.models import Base
from tripl.models.event_metric import EventMetric
from tripl.models.scan_config import ScanConfig
from tripl.tests.test_replay_live_catalog import (
    _BUCKET,
    _TEMPLATED,
    _Adapter,
    _add_event,
    _add_event_type,
    _add_job,
    _replay,
    _seed_config,
    _snapshot,
)
from tripl.worker.tasks.metrics import tasks as metrics
from tripl.worker.tasks.metrics.generation import ReplayGenerationResult, groups_in_scan

_COLUMNS = ["event_name", "user_id", "kind"]


@pytest.fixture
def session_factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'replay_scan_scope.db'}")
    Base.metadata.create_all(engine)
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


def _seed_two_scans_types(factory: sessionmaker[Session], evidence: str) -> ScanConfig:
    """``pv`` belongs to the replayed scan, ``mobile`` to another one.

    Each type's event asks for a breakdown column of its own.
    """
    with factory() as session:
        config, page_view = _seed_config(session, grouped=True)
        login = _add_event(session, page_view, "Login", "${user_id}")
        login.metric_breakdown_columns = ["user_id"]
        mobile = _add_event_type(session, config.project_id, "mobile")
        tap = _add_event(session, mobile, "Tap", "${user_id}")
        tap.metric_breakdown_columns = ["event_name"]
        if evidence == "snapshot":
            _add_job(
                session,
                config,
                {"generation_snapshot": _snapshot(page_view, _TEMPLATED, [login], grouped=True)},
            )
        elif evidence == "stored metrics":
            session.add(
                EventMetric(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    event_type_id=page_view.id,
                    bucket=_BUCKET - timedelta(days=3),
                    count=1,
                )
            )
        session.commit()
        return config


class _BreakdownRecorder(_Adapter):
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        super().__init__(_COLUMNS, rows)
        self.queried: list[str] = []

    def get_time_bucketed_breakdown_counts_multi(
        self, _query: str, _time: str, _interval: str, columns: list[str], *_: Any, **__: Any
    ) -> tuple[list[str], list[str], list[tuple[object, ...]]]:
        self.queried.extend(columns)
        return self._columns, [], []


@pytest.mark.parametrize("evidence", ["snapshot", "stored metrics", "rows only"])
@pytest.mark.parametrize("mobile_arrives", [False, True])
def test_only_types_the_replay_meets_add_breakdown_columns(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    evidence: str,
    mobile_arrives: bool,
) -> None:
    config = _seed_two_scans_types(session_factory, evidence)
    rows: list[tuple[object, ...]] = [(_BUCKET, "Login", "u1", "pv", 3)]
    if mobile_arrives:
        rows.append((_BUCKET, "Tap", "u1", "mobile", 2))
    adapter = _BreakdownRecorder(rows)

    _replay(session_factory, monkeypatch, config, adapter)

    assert set(adapter.queried) == ({"user_id", "event_name"} if mobile_arrives else {"user_id"})


class _JsonAdapter(_Adapter):
    def get_columns(self, base_query: str) -> list[ColumnInfo]:
        return [*super().get_columns(base_query), ColumnInfo("properties", "JSON")]


@pytest.mark.parametrize(
    ("evidence", "sampled"),
    [
        ("snapshot", {"pv"}),
        ("stored metrics", {"pv"}),
        # Nothing tells the types apart yet, so none is left without samples.
        ("none", {"pv", "mobile"}),
    ],
)
def test_json_sampling_reads_only_events_of_the_scan(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    evidence: str,
    sampled: set[str],
) -> None:
    config = _seed_two_scans_types(session_factory, evidence)
    offered: list[str] = []

    def _record(
        *, json_value_path_map: dict[str, list[str]], replay_events: list[Any], **_: Any
    ) -> dict[str, list[str]]:
        offered.extend(event.metric_breakdown_columns[0] for event in replay_events)
        return json_value_path_map

    monkeypatch.setattr(metrics, "_augment_json_value_paths_for_replay_tokens", _record)
    _replay(session_factory, monkeypatch, config, _JsonAdapter(_COLUMNS, []))

    type_of = {"user_id": "pv", "event_name": "mobile"}
    assert {type_of[column] for column in offered} == sampled


def test_known_groups_come_before_the_ones_a_chunk_happens_to_hold() -> None:
    """The first columns win the property cap, so a visitor must not take a slot."""
    results: dict[str, GenerationResult] = {
        "visitor": ReplayGenerationResult(produced_by_scan=False),
        "foreign": ReplayGenerationResult(produced_by_scan=False),
        "known": ReplayGenerationResult(),
        "live": GenerationResult(),
    }
    assert list(groups_in_scan(results)) == ["known", "live"]
    assert list(groups_in_scan(results, seen={"visitor", "known"})) == ["known", "live", "visitor"]
