"""Parity pins for the volume and catalog-metric detection passes.

``_recalculate_metric_anomalies`` loads each scope's points, resolves its
settings (project settings plus any per-scope override), runs the detector and
then rewrites the scope's window. These tests capture the rows that pass writes
on one fixed project, so a refactor of the scoring step (tripl-1m41, part A)
can be checked against the behaviour it replaces:

* a count scope with a clear spike and drop (project total, event type, event);
* a fractional catalog metric (a ``fact`` ratio) and a count-shaped one;
* an event with a stored per-scope override;
* an event with too little history to be scored;
* a provably silent event whose stale window rows must still be cleared;
* the late-source drop hold, which withholds new drops.

The fixture is deterministic: a week-aligned base keeps every bucket on the
same hour of day and day of week whenever the test runs, and the jitter comes
from a fixed linear congruential sequence, not from ``random``. The expected
rows are a snapshot of what the live path wrote before the refactor.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.analyzers.anomaly_detector import (
    SCOPE_EVENT,
    SCOPE_METRIC,
)
from tripl.core.bucketing import to_utc
from tripl.models.anomaly_scope_override import AnomalyScopeOverride
from tripl.models.domain_enums import (
    MetricKind,
)
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_baseline import MetricBaseline
from tripl.models.metric_definition import MetricDefinition
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.tests._scoring_series import (
    _BASE,
    _EVAL_END,
    _EVAL_START,
    _HOUR,
    _RATIO_SPIKE_AT,
    _Fixture,
    _seed,
)
from tripl.worker.tasks.metrics import detect as metrics_detect


def _offset(bucket: datetime) -> int:
    """A bucket as its offset from the window start, in buckets."""
    return int((to_utc(bucket) - _EVAL_START) / _HOUR)


_Row = tuple[str, str, int, str, str, float, float, float]


def _anomaly_rows(session: Session, fixture: _Fixture) -> list[_Row]:
    rows = session.execute(select(MetricAnomaly)).scalars()
    return sorted(
        (
            fixture.labels[row.scope_ref],
            str(row.scope_type),
            _offset(row.bucket),
            str(row.direction),
            str(row.detector_kind),
            row.actual_count,
            row.expected_count,
            row.z_score,
        )
        for row in rows
    )


def _assert_rows(actual: list[_Row], expected: list[_Row]) -> None:
    """Exact on which rows exist; float columns within a cross-platform margin."""
    assert [row[:5] for row in actual] == [row[:5] for row in expected]
    for got, want in zip(actual, expected, strict=True):
        assert got[5:] == pytest.approx(want[5:], rel=1e-3, abs=1e-3), got[:3]


def _baseline_counts(session: Session, fixture: _Fixture) -> dict[str, tuple[int, int, int]]:
    """Per scope: how many baseline rows, and the first and last offsets."""
    summary: dict[str, list[int]] = {}
    for row in session.execute(select(MetricBaseline)).scalars():
        summary.setdefault(fixture.labels[row.scope_ref], []).append(_offset(row.bucket))
    return {
        label: (len(offsets), min(offsets), max(offsets))
        for label, offsets in sorted(summary.items())
    }


def _run(
    session: Session,
    fixture: _Fixture,
    *,
    hold_drops: bool = False,
    held: list[int] | None = None,
) -> int:
    detected = metrics_detect._recalculate_metric_anomalies(
        session,
        fixture.config,
        evaluation_start=_EVAL_START,
        evaluation_end=_EVAL_END,
        hold_drops=hold_drops,
        held=held,
    )
    session.commit()
    return detected


# What the live path wrote before the scoring step was extracted.
#
# * ``total`` also flags offsets 0-5: the young event's series joins the
#   project total ten buckets before the window, a real level shift.
# * ``event:tuned`` carries the same spike and drop as ``event:busy`` but its
#   override (sigma 50) keeps both out; its baselines are still written.
# * ``event:silent`` is skipped as provably silent, and its stale row is gone.
# * ``event:young`` / ``type:other`` have 40 buckets of history against a
#   72-bucket minimum, so neither writes a row or a baseline.
# * ``metric:ratio`` is fractional: no volume gate, detector kind
#   ``fractional``. Catalog metrics store no baselines.
_PINNED_ROWS: list[_Row] = [
    ("event:busy", "event", 10, "spike", "phase", 358.0, 117.5075, 22.185),
    ("event:busy", "event", 20, "drop", "phase", 13.0, 64.9744, -6.448),
    ("metric:ratio", "metric", 12, "spike", "fractional", 0.9, 0.3971, 25.325),
    ("metric:signups", "metric", 18, "drop", "phase", 6.3, 59.0491, -6.864),
    ("total", "project_total", 0, "spike", "phase", 300.0, 230.2083, 4.6),
    ("total", "project_total", 1, "spike", "phase", 331.0, 253.7605, 4.849),
    ("total", "project_total", 2, "spike", "phase", 364.0, 282.9203, 4.82),
    ("total", "project_total", 3, "spike", "phase", 384.0, 307.7353, 4.347),
    ("total", "project_total", 4, "spike", "phase", 403.0, 329.5174, 4.048),
    ("total", "project_total", 5, "spike", "phase", 412.0, 350.8037, 3.267),
    ("total", "project_total", 10, "spike", "phase", 1077.0, 335.9534, 40.43),
    ("total", "project_total", 20, "drop", "phase", 91.0, 169.892, -6.053),
    ("type:page", "event_type", 10, "spike", "phase", 718.0, 238.099, 31.101),
    ("type:page", "event_type", 20, "drop", "phase", 26.0, 129.8944, -9.116),
]
_PINNED_BASELINES = {
    "event:busy": (30, 0, 29),
    "event:tuned": (30, 0, 29),
    "total": (30, 0, 29),
    "type:page": (30, 0, 29),
}


def test_live_path_writes_the_pinned_rows(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        fixture = _seed(session)

        detected = _run(session, fixture)

        _assert_rows(_anomaly_rows(session, fixture), _PINNED_ROWS)
        assert _baseline_counts(session, fixture) == _PINNED_BASELINES
        assert detected == len(_PINNED_ROWS)


def test_rerun_over_the_same_window_writes_the_same_rows(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The window rewrite is idempotent: a second pass replaces, never adds."""
    with sync_session_factory() as session:
        fixture = _seed(session)
        _run(session, fixture)

        detected = _run(session, fixture)

        _assert_rows(_anomaly_rows(session, fixture), _PINNED_ROWS)
        assert _baseline_counts(session, fixture) == _PINNED_BASELINES
        assert detected == len(_PINNED_ROWS)


def test_drop_hold_withholds_new_volume_drops_only(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A late source keeps spikes and catalog-metric drops, and counts the rest.

    The hold is applied by the write step, per volume scope, in loop order:
    project total, then event types, then events (the silent and too-young
    scopes report zero). Catalog metrics never take the hold.
    """
    with sync_session_factory() as session:
        fixture = _seed(session)
        held: list[int] = []

        detected = _run(session, fixture, hold_drops=True, held=held)

        expected = [
            row for row in _PINNED_ROWS if not (row[3] == "drop" and row[1] != SCOPE_METRIC)
        ]
        _assert_rows(_anomaly_rows(session, fixture), expected)
        assert detected == len(expected)
        assert sum(held) == 3
        assert len(held) == 7


def test_the_override_is_what_keeps_the_tuned_event_quiet(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Without its stored override the tuned event flags like its twin."""
    with sync_session_factory() as session:
        fixture = _seed(session)
        session.execute(delete(AnomalyScopeOverride))
        session.commit()

        _run(session, fixture)

        tuned = [row[2:4] for row in _anomaly_rows(session, fixture) if row[0] == "event:tuned"]
        assert tuned == [(10, "spike"), (20, "drop")]


def test_the_scorers_answer_what_the_live_path_writes_without_writing(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The extracted scoring step reads only, and agrees with the stored rows."""
    with sync_session_factory() as session:
        fixture = _seed(session)
        config = fixture.config
        refs = {label: ref for ref, label in fixture.labels.items()}
        project_settings = session.execute(select(ProjectAnomalySettings)).scalar_one()
        settings = metrics_detect._build_anomaly_settings(project_settings)
        overrides = metrics_detect._load_scope_overrides(
            session, project_id=config.project_id, scan_config_id=config.id
        )
        stored_before = session.execute(select(MetricAnomaly.id)).scalars().all()
        history_from = metrics_detect.volume_history_from(
            config, settings, interval=_HOUR, evaluation_start=_EVAL_START
        )

        def volume(label: str, max_count: float | None = None) -> list[tuple[int, str]]:
            score = metrics_detect.score_volume_scope(
                session,
                scan_config_id=config.id,
                scope_type=SCOPE_EVENT,
                scope_ref=refs[label],
                settings=settings,
                overrides=overrides,
                interval=_HOUR,
                history_from=history_from,
                evaluation_start=_EVAL_START,
                evaluation_end=_EVAL_END,
                covered_buckets=None,
                settling_buckets=0,
                max_count=max_count,
            )
            return [(_offset(a.bucket), str(a.direction)) for a in score.result.anomalies]

        assert volume("event:busy") == [(10, "spike"), (20, "drop")]
        assert volume("event:tuned") == []
        # The silent prefilter answers empty without loading the series.
        assert volume("event:silent", max_count=2.0) == []

        metric = session.get(MetricDefinition, uuid.UUID(refs["metric:ratio"]))
        assert metric is not None
        grid = metrics_detect._resolve_metric_grid(session, metric)
        score = metrics_detect.score_catalog_metric(
            session,
            config,
            metric=metric,
            grid=grid,
            settings=settings,
            overrides=overrides,
            evaluation_start=_EVAL_START,
            evaluation_end=_EVAL_END,
            scan_covered_buckets=None,
            settling_delay=metrics_detect.NO_INGESTION_SETTLING,
            coverage_memo={},
        )
        assert score is not None
        assert score.evaluation_start == _EVAL_START
        assert score.settings.min_expected_count == pytest.approx(1e-6)
        assert [(_offset(a.bucket), str(a.kind)) for a in score.result.anomalies] == [
            (12, "fractional")
        ]

        assert not session.new and not session.dirty and not session.deleted
        assert session.execute(select(MetricAnomaly.id)).scalars().all() == stored_before
        # Only the two stale baselines the fixture seeded.
        assert len(session.execute(select(MetricBaseline.id)).scalars().all()) == 2


def _score_ratio(
    session: Session,
    fixture: _Fixture,
    *,
    evaluation_start: datetime = _EVAL_START,
) -> metrics_detect.ScopeScore:
    config = fixture.config
    refs = {label: ref for ref, label in fixture.labels.items()}
    project_settings = session.execute(select(ProjectAnomalySettings)).scalar_one()
    settings = metrics_detect._build_anomaly_settings(project_settings)
    overrides = metrics_detect._load_scope_overrides(
        session, project_id=config.project_id, scan_config_id=config.id
    )
    metric = session.get(MetricDefinition, uuid.UUID(refs["metric:ratio"]))
    assert metric is not None
    score = metrics_detect.score_catalog_metric(
        session,
        config,
        metric=metric,
        grid=metrics_detect._resolve_metric_grid(session, metric),
        settings=settings,
        overrides=overrides,
        evaluation_start=evaluation_start,
        evaluation_end=_EVAL_END,
        scan_covered_buckets=None,
        settling_delay=metrics_detect.NO_INGESTION_SETTLING,
        coverage_memo={},
    )
    assert score is not None
    return score


def test_a_metric_override_lands_before_the_fractional_floor(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A ratchet on a ratio keeps its sigma but never brings back the count gate."""
    with sync_session_factory() as session:
        fixture = _seed(session)
        ratio_ref = next(ref for ref, label in fixture.labels.items() if label == "metric:ratio")
        session.add(
            AnomalyScopeOverride(
                id=uuid.uuid4(),
                project_id=fixture.config.project_id,
                scan_config_id=fixture.config.id,
                scope_type=SCOPE_METRIC,
                scope_ref=ratio_ref,
                sigma_threshold=3.5,
                min_expected_count=50,
            )
        )
        session.commit()

        score = _score_ratio(session, fixture)
        _run(session, fixture)

        assert score.settings.sigma_threshold == pytest.approx(3.5)
        assert score.settings.min_expected_count == pytest.approx(1e-6)
        ratio = [row[2:5] for row in _anomaly_rows(session, fixture) if row[0] == "metric:ratio"]
        assert ratio == [(12, "spike", "fractional")]


def test_a_metric_window_is_widened_onto_its_grid(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A narrow caller window still re-scores the trailing buckets of the grid."""
    with sync_session_factory() as session:
        fixture = _seed(session)

        score = _score_ratio(session, fixture, evaluation_start=_EVAL_END - _HOUR)

        assert (
            score.evaluation_start
            == _EVAL_END - _HOUR * metrics_detect.ANOMALY_TRAILING_REEVAL_BUCKETS
        )
        assert [_offset(a.bucket) for a in score.result.anomalies] == [_RATIO_SPIKE_AT]


def test_a_silent_scope_is_skipped_before_its_points_are_loaded(
    sync_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    with sync_session_factory() as session:
        fixture = _seed(session)
        config = fixture.config
        silent_ref = next(ref for ref, label in fixture.labels.items() if label == "event:silent")
        project_settings = session.execute(select(ProjectAnomalySettings)).scalar_one()
        settings = metrics_detect._build_anomaly_settings(project_settings)

        def fail(*args: object, **kwargs: object) -> None:
            raise AssertionError("points were loaded for a provably silent scope")

        monkeypatch.setattr(metrics_detect, "_load_scope_points", fail)

        score = metrics_detect.score_volume_scope(
            session,
            scan_config_id=config.id,
            scope_type=SCOPE_EVENT,
            scope_ref=silent_ref,
            settings=settings,
            overrides={},
            interval=_HOUR,
            history_from=_BASE,
            evaluation_start=_EVAL_START,
            evaluation_end=_EVAL_END,
            covered_buckets=None,
            settling_buckets=0,
            max_count=2.0,
        )

        assert score.result.anomalies == []


def test_the_coverage_memo_is_keyed_on_how_far_back_the_history_reaches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A deeper history (another settings side) must not reuse a shallower set."""
    source_id = uuid.uuid4()
    calls: list[datetime] = []

    def fake_jobs(*_: object, history_from: datetime, **__: object) -> set[datetime]:
        calls.append(history_from)
        return {history_from}

    monkeypatch.setattr(metrics_detect, "_metric_source_config_ids", lambda *a, **k: [source_id])
    monkeypatch.setattr(metrics_detect, "covered_buckets_from_scan_jobs", fake_jobs)
    metric = MetricDefinition(kind=MetricKind.event_composition.value)
    config = SimpleNamespace(id=uuid.uuid4(), interval="1d")
    grid = SimpleNamespace(interval="1h")
    memo: metrics_detect.CoverageMemo = {}

    def covered(history_from: datetime) -> set[datetime] | None:
        return metrics_detect._metric_covered_buckets(
            None,  # type: ignore[arg-type]
            config,  # type: ignore[arg-type]
            metric=metric,
            grid=grid,  # type: ignore[arg-type]
            delta=_HOUR,
            history_from=history_from,
            evaluation_end=_EVAL_END,
            scan_covered_buckets=None,
            memo=memo,
        )

    shallow = covered(_BASE)
    assert covered(_BASE) == shallow
    deep = covered(_BASE - timedelta(days=7))

    assert len(calls) == 2
    assert shallow != deep
