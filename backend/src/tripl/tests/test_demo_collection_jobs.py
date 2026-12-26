"""The collection jobs a demo build and its history fill run, at every hour of the day.

Whatever the hour, every job hands its alert deliveries to the caller, exactly
one job per pass scores, and only the live collection carries no window.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.config import settings
from tripl.services.demo import demo_status
from tripl.worker.demo import pipeline
from tripl.worker.demo.context import DemoContext
from tripl.worker.tasks.metrics import demo_window
from tripl.worker.tasks.metrics.tasks import execute_collect_metrics


@dataclass
class _Job:
    time_from: str | None
    time_to: str | None
    enqueue_delivery: Callable[[str], object]
    skip_detection: bool
    evaluation_from: datetime | None


@dataclass
class _JobSession:
    jobs: list[_Job] = field(default_factory=list)

    async def run_sync(self, fn: object, *args: object, **kwargs: object) -> None:
        if fn is execute_collect_metrics:
            _config_id, _job_id, *window = args
            self.jobs.append(_Job(*window, **kwargs))  # type: ignore[arg-type]


class _JobsDone(Exception):
    pass


@pytest.fixture
def completed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Stub the bookkeeping around the jobs; what each job was called when it completed."""
    names: list[str] = []

    async def _new_job(*_args: object) -> uuid.UUID:
        return uuid.uuid4()

    async def _require_completed(_session: object, _job_id: uuid.UUID, what: str) -> None:
        names.append(what)

    async def _no_summaries(*_args: object, **_kwargs: object) -> list[object]:
        return []

    async def _stop(*_args: object, **_kwargs: object) -> None:
        raise _JobsDone

    monkeypatch.setattr(settings, "demo_history_days", demo_status.DEMO_HISTORY_DAYS)
    monkeypatch.setattr(pipeline, "_new_job", _new_job)
    # Its full collection after every job is minutes over these stubbed ones.
    monkeypatch.setattr(pipeline, "_collector_paused", nullcontext)
    monkeypatch.setattr(pipeline, "_require_completed", _require_completed)
    monkeypatch.setattr(demo_status, "replay_summaries", _no_summaries)
    monkeypatch.setattr(pipeline, "collect_catalog_metrics", _stop)
    monkeypatch.setattr(
        demo_window, "demo_warehouse_horizon", lambda _now: datetime(2000, 1, 1, tzinfo=UTC)
    )
    return names


def _ctx(hour: int) -> DemoContext:
    return DemoContext(
        project_id=uuid.uuid4(),
        branch_id=uuid.uuid4(),
        slug="demo-jobs",
        now=datetime(2026, 10, 12, hour, tzinfo=UTC),
        scan_config_id=uuid.uuid4(),
    )


def _assert_one_scoring_job(
    jobs: list[_Job], scored: tuple[datetime, datetime], now: datetime
) -> None:
    scored_from, scored_to = scored
    for job in jobs:
        ends_at = now if job.time_to is None else datetime.fromisoformat(job.time_to)
        scores = ends_at == scored_to
        assert job.skip_detection is not scores
        assert job.evaluation_from == (scored_from if scores else None)
    assert [job.skip_detection for job in jobs].count(False) == 1


def _assert_deliveries_reach(jobs: list[_Job], deliveries: list[str]) -> None:
    for index, job in enumerate(jobs):
        job.enqueue_delivery(str(index))
    assert deliveries == [str(index) for index in range(len(jobs))]


@pytest.mark.asyncio
@pytest.mark.parametrize("hour", range(24))
async def test_the_first_build_scores_once(hour: int, completed: list[str]) -> None:
    ctx, session, deliveries = _ctx(hour), _JobSession(), list[str]()
    await pipeline.run_history_stage(cast(AsyncSession, session), ctx, deliveries=deliveries)

    start = demo_status.first_build_start(ctx.now)
    _assert_one_scoring_job(session.jobs, pipeline.scoring_window(ctx.now, start), ctx.now)
    _assert_deliveries_reach(session.jobs, deliveries)
    assert completed == [
        "metrics collection" if job.time_from is None else "replay" for job in session.jobs
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("hour", range(24))
async def test_the_fill_stores_then_scores_once_and_collects_live_last(
    hour: int, completed: list[str]
) -> None:
    ctx, session, deliveries = _ctx(hour), _JobSession(), list[str]()
    with pytest.raises(_JobsDone):
        await pipeline.fill_history(cast(AsyncSession, session), ctx, deliveries=deliveries)

    _assert_one_scoring_job(session.jobs, pipeline.scoring_window(ctx.now), ctx.now)
    _assert_deliveries_reach(session.jobs, deliveries)
    stored = len(pipeline.fill_windows(ctx.now))
    assert completed[:stored] == ["history replay"] * stored
    assert completed[stored:] in (
        ["history scoring", "metrics collection"],
        ["metrics collection"],
    )
    assert [job.time_from is None for job in session.jobs] == [False] * (len(completed) - 1) + [
        True
    ]
