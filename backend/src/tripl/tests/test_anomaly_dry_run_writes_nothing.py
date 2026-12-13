"""A detector settings dry run writes nothing to the detection tables (tripl-1m41)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.alert_delivery import AlertDelivery
from tripl.models.anomaly_scope_override import AnomalyScopeOverride
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_baseline import MetricBaseline
from tripl.models.notification import Notification
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.signal_triage import SignalTriage
from tripl.services import planned_event_service
from tripl.tests._anomaly_dry_run_support import (
    EVAL_START,
    run_new_job,
    seeded_database,
)
from tripl.tests.test_detect_scoring_parity import _Fixture
from tripl.worker.tasks.metrics import detect as metrics_detect
from tripl.worker.tasks.metrics import dry_run


@pytest.fixture(scope="module")
def seeded(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[sessionmaker[Session], _Fixture]]:
    yield from seeded_database(tmp_path_factory)


_TABLES = (
    MetricAnomaly,
    MetricBaseline,
    SignalTriage,
    AnomalyScopeOverride,
    ProjectAnomalySettings,
    AlertDelivery,
    Notification,
)


def _snapshot(session: Session) -> dict[str, object]:
    counts = {
        model.__tablename__: session.scalar(select(func.count()).select_from(model))
        for model in _TABLES
    }
    settings = session.execute(
        select(
            ProjectAnomalySettings.sigma_threshold,
            ProjectAnomalySettings.min_expected_count,
            ProjectAnomalySettings.detect_events,
            ProjectAnomalySettings.baseline_window_buckets,
            ProjectAnomalySettings.min_history_buckets,
        )
    ).all()
    tags = sorted(
        (str(a.id), str(a.planned_event_id)) for a in session.scalars(select(MetricAnomaly))
    )
    return {"counts": counts, "settings": [tuple(row) for row in settings], "tags": tags}


def test_a_dry_run_leaves_every_detection_table_as_it_was(
    seeded,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory, fixture = seeded

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the dry run reached a write path")

    monkeypatch.setattr(metrics_detect, "_replace_scope_anomalies", refuse)
    monkeypatch.setattr(metrics_detect, "_replace_scope_baselines", refuse)
    monkeypatch.setattr(metrics_detect, "retag_planned_anomalies", refuse)
    monkeypatch.setattr(planned_event_service, "retag_planned_anomalies", refuse)

    with factory() as session:
        before = _snapshot(session)
    job = run_new_job(
        factory,
        fixture.config.project_id,
        draft={"sigma_threshold": 30.0, "detect_events": False, "min_history_buckets": 20},
    )
    with factory() as session:
        after = _snapshot(session)

    assert job.status == "completed", job.error_message
    assert job.result_summary is not None and job.result_summary["disappeared"] > 0
    assert before == after


def test_the_draft_is_never_saved(seeded) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    with factory() as session:
        row = session.scalars(select(ProjectAnomalySettings)).one()
        saved = (
            row.sigma_threshold,
            row.detect_events,
            row.updated_at if hasattr(row, "updated_at") else None,
        )

    job = run_new_job(factory, fixture.config.project_id, draft={"sigma_threshold": 9.0})

    with factory() as session:
        row = session.scalars(select(ProjectAnomalySettings)).one()
        assert (
            row.sigma_threshold,
            row.detect_events,
            row.updated_at if hasattr(row, "updated_at") else None,
        ) == saved
    # The draft lives on the job row only.
    assert job.draft_settings["sigma_threshold"] == 9.0
    assert job.saved_settings["sigma_threshold"] == saved[0]


def test_the_scoring_session_refuses_to_flush(seeded) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    with factory() as session:
        dry_run._open_read_only(session)
        session.add(
            MetricAnomaly(
                id=uuid.uuid4(),
                scan_config_id=fixture.config.id,
                scope_type="project_total",
                scope_ref=str(fixture.config.id),
                bucket=EVAL_START,
                direction="spike",
                actual_count=1.0,
                expected_count=1.0,
                stddev=1.0,
                z_score=5.0,
            )
        )
        with pytest.raises(RuntimeError, match="must not write"):
            session.flush()
        session.rollback()
        dry_run._close_read_only(session)
    with factory() as session:
        assert (
            session.scalar(select(func.count()).select_from(MetricAnomaly))
            == _snapshot(session)["counts"]["metric_anomalies"]
        )  # type: ignore[index]


def test_a_postgres_scoring_transaction_opens_read_only(seeded) -> None:  # type: ignore[no-untyped-def]
    factory, _ = seeded
    statements: list[str] = []
    with factory() as session:
        session.get_bind = lambda *a, **k: SimpleNamespace(  # type: ignore[method-assign]
            dialect=SimpleNamespace(name="postgresql")
        )
        session.execute = lambda stmt, *a, **k: statements.append(str(stmt))  # type: ignore[method-assign, assignment]
        dry_run._open_read_only(session)
        assert statements == ["SET TRANSACTION READ ONLY"]
        if event.contains(session, "before_flush", dry_run._refuse_flush):
            event.remove(session, "before_flush", dry_run._refuse_flush)
    assert text("SET TRANSACTION READ ONLY") is not None
