"""The shared life of a job row: who writes its closing status, and what a stop undoes."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.errors import CollectionError
from tripl.models.data_source import DataSource
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_dry_run_job import ScanDryRunJob
from tripl.models.scan_job import ScanJob
from tripl.models.scan_preview_job import ScanPreviewJob
from tripl.worker.tasks import _job_runs

CLOSED_AT = datetime(2026, 9, 12, 8, 0)
SUMMARY: dict[str, object] = {"mode": "probe"}
Factory = sessionmaker[Session]


class _Counter:
    """Stands in for ``scan_runs_total``: the statuses counted, in order."""

    def __init__(self) -> None:
        self.statuses: list[str] = []

    def labels(self, *, status: str) -> _Counter:
        self.statuses.append(status)
        return self

    def inc(self) -> None:
        return None


@pytest.fixture
def published(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    statuses: list[str] = []
    monkeypatch.setattr(
        _job_runs.realtime,
        "publish_project_event",
        lambda _id, _slug, _event, payload: statuses.append(payload["status"]),
    )
    return statuses


def _seed(factory: Factory) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """The project's data source, a scan config and its pending job."""
    with factory() as session:
        project = Project(id=uuid.uuid4(), name="Runs", slug="runs", description="")
        source = DataSource(name="ds", db_type="clickhouse", host="h", database_name="d")
        session.add_all([project, source])
        session.flush()
        config = ScanConfig(
            project_id=project.id, data_source_id=source.id, name="before", base_query="SELECT 1"
        )
        session.add(config)
        session.flush()
        job = ScanJob(scan_config_id=config.id, status="pending")
        session.add(job)
        session.commit()
        return source.id, config.id, job.id


def _close_from_outside(factory: Factory, job_id: uuid.UUID, status: str) -> None:
    with factory() as session:
        job = session.get_one(ScanJob, job_id)
        job.status = status
        job.completed_at = CLOSED_AT
        job.error_message = "closed from outside"
        session.commit()


def _run(
    factory: Factory,
    config_id: uuid.UUID,
    job_id: uuid.UUID,
    counter: _Counter,
    *,
    before_commit: Callable[[], None] = lambda: None,
    after_commit: Callable[[], None] = lambda: None,
) -> dict[str, object]:
    def body(session: Session, config: ScanConfig, job: ScanJob) -> dict[str, object]:
        _job_runs.mark_running(session, job)
        before_commit()
        config.name = "after"
        _job_runs.commit_unless_cancelled(session, job)
        after_commit()
        return SUMMARY

    with factory() as session:
        return _job_runs.run_scan_job(
            session,
            str(config_id),
            str(job_id),
            body,
            task_name="probe",
            task_id="queue-job",
            runs_total=counter,  # type: ignore[arg-type]
        )


def _rows(factory: Factory) -> tuple[ScanJob, str]:
    with factory() as session:
        return session.scalars(select(ScanJob)).one(), session.scalars(
            select(ScanConfig.name)
        ).one()


def test_a_finished_job_is_completed_counted_and_published(
    sync_session_factory: Factory, published: list[str]
) -> None:
    _, config_id, job_id = _seed(sync_session_factory)
    counter = _Counter()

    assert _run(sync_session_factory, config_id, job_id, counter) == SUMMARY

    job, name = _rows(sync_session_factory)
    assert (job.status, job.result_summary, job.celery_task_id) == (
        "completed",
        SUMMARY,
        "queue-job",
    )
    assert job.started_at is not None and job.completed_at is not None
    assert name == "after"
    assert counter.statuses == published == ["completed"]


def test_a_stop_before_the_commit_discards_the_work(
    sync_session_factory: Factory, published: list[str]
) -> None:
    _, config_id, job_id = _seed(sync_session_factory)
    counter = _Counter()

    result = _run(
        sync_session_factory,
        config_id,
        job_id,
        counter,
        before_commit=lambda: _close_from_outside(sync_session_factory, job_id, "cancelled"),
    )

    assert result == {"cancelled": True, "scan_config_id": str(config_id)}
    job, name = _rows(sync_session_factory)
    assert (job.status, job.result_summary, job.error_message, name) == (
        "cancelled",
        None,
        "closed from outside",
        "before",
    )
    assert counter.statuses == ["cancelled"]
    assert published == []


@pytest.mark.parametrize("closed_as", ["cancelled", "failed", "completed"])
@pytest.mark.parametrize("body_fails", [False, True])
def test_a_row_somebody_closed_keeps_their_verdict(
    sync_session_factory: Factory, published: list[str], closed_as: str, body_fails: bool
) -> None:
    _, config_id, job_id = _seed(sync_session_factory)
    counter = _Counter()

    def close() -> None:
        _close_from_outside(sync_session_factory, job_id, closed_as)
        if body_fails:
            raise RuntimeError("the connection died")

    if body_fails:
        with pytest.raises(RuntimeError):
            _run(sync_session_factory, config_id, job_id, counter, after_commit=close)
    else:
        assert _run(sync_session_factory, config_id, job_id, counter, after_commit=close) == SUMMARY

    job, _ = _rows(sync_session_factory)
    assert job.completed_at is not None
    assert (job.status, job.error_message, job.completed_at.replace(tzinfo=None)) == (
        closed_as,
        "closed from outside",
        CLOSED_AT,
    )
    assert job.result_summary == (None if body_fails else SUMMARY)
    assert counter.statuses == published == [closed_as]


@pytest.mark.parametrize("closed_as", ["cancelled", "failed", "completed"])
def test_a_closed_job_never_starts(
    sync_session_factory: Factory, published: list[str], closed_as: str
) -> None:
    _, config_id, job_id = _seed(sync_session_factory)
    _close_from_outside(sync_session_factory, job_id, closed_as)
    counter = _Counter()

    result = _run(sync_session_factory, config_id, job_id, counter)

    assert result["cancelled" if closed_as == "cancelled" else "skipped"] is True
    job, name = _rows(sync_session_factory)
    assert (job.started_at, name) == (None, "before")
    assert counter.statuses == published == []


def _fail() -> None:
    raise CollectionError("raise the row limit")


def test_a_failed_job_is_failed_counted_and_published(
    sync_session_factory: Factory, published: list[str]
) -> None:
    _, config_id, job_id = _seed(sync_session_factory)
    counter = _Counter()

    with pytest.raises(CollectionError):
        _run(sync_session_factory, config_id, job_id, counter, before_commit=_fail)

    job, name = _rows(sync_session_factory)
    assert (job.status, job.error_message, name) == (
        "failed",
        "Scan failed: raise the row limit",
        "before",
    )
    assert counter.statuses == published == ["failed"]


def _draft(factory: Factory, model: type[ScanPreviewJob] | type[ScanDryRunJob]) -> uuid.UUID:
    source_id, config_id, _ = _seed(factory)
    with factory() as session:
        project_id = session.scalars(select(Project.id).where(Project.slug == "runs")).one()
        job = (
            ScanPreviewJob(project_id=project_id, data_source_id=source_id, base_query="SELECT 1")
            if model is ScanPreviewJob
            else ScanDryRunJob(project_id=project_id, scan_config_id=config_id)
        )
        session.add(job)
        session.commit()
        return job.id


@pytest.mark.parametrize("model", [ScanPreviewJob, ScanDryRunJob])
@pytest.mark.parametrize("fails", [False, True])
def test_a_draft_job_stores_its_payload_or_its_error(
    sync_session_factory: Factory,
    model: type[ScanPreviewJob] | type[ScanDryRunJob],
    fails: bool,
) -> None:
    job_id = _draft(sync_session_factory, model)

    def body(session: Session, job: ScanPreviewJob | ScanDryRunJob) -> dict[str, object]:
        _job_runs.mark_running(session, job)
        if fails:
            _fail()
        return SUMMARY

    if fails:
        with pytest.raises(CollectionError):
            _job_runs.run_draft_job(model, str(job_id), body)
    else:
        assert _job_runs.run_draft_job(model, str(job_id), body) == SUMMARY

    with sync_session_factory() as session:
        job = session.get_one(model, job_id)
        assert job.started_at is not None and job.completed_at is not None
        assert (job.status, job.result_summary, job.error_message) == (
            ("failed", None, "Scan failed: raise the row limit")
            if fails
            else ("completed", SUMMARY, None)
        )
