"""Switching a detection scope off clears its evaluated window, and only that."""

from datetime import datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.core.analyzers.anomaly_detector import SCOPE_EVENT, SCOPE_EVENT_TYPE, SCOPE_PROJECT_TOTAL
from tripl.core.bucketing import to_utc
from tripl.models.domain_enums import MetricBreakdownAnomalyKind
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_baseline import MetricBaseline
from tripl.models.metric_breakdown_anomaly import MetricBreakdownAnomaly
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig
from tripl.tests._series_reads import _BASE, _BUCKETS, _HOUR, _WINDOW, _seed
from tripl.worker.tasks.metrics import detect

_START = _BASE + _HOUR * (_BUCKETS - _WINDOW)
_END = _BASE + _HOUR * _BUCKETS
_SWITCHES = {
    SCOPE_PROJECT_TOTAL: "detect_project_total",
    SCOPE_EVENT_TYPE: "detect_event_types",
    SCOPE_EVENT: "detect_events",
}
_SCORE = {
    "actual_count": 1,
    "expected_count": 9.0,
    "stddev": 1.0,
    "z_score": -8.0,
    "direction": "drop",
}


def _seed_rows(session: Session, config: ScanConfig, scope_type: str) -> None:
    """One row of every kind just before the window and at both of its edges."""
    for bucket in (_START - _HOUR, _START, _END - _HOUR):
        place = {
            "scan_config_id": config.id,
            "scope_type": scope_type,
            "scope_ref": "stale",
            "bucket": bucket,
        }
        session.add(MetricAnomaly(**place, **_SCORE))
        session.add(MetricBaseline(**place, expected_count=9.0, effective_stddev=1.0))
        session.add_all(
            MetricBreakdownAnomaly(
                **place,
                **_SCORE,
                kind=kind,
                breakdown_column="platform",
                breakdown_value="ios",
                is_other=False,
            )
            for kind in MetricBreakdownAnomalyKind
        )
    session.commit()


def _stale(session: Session, scope_type: str) -> dict[str, list[datetime]]:
    found: dict[str, list[datetime]] = {}
    for model in (MetricAnomaly, MetricBaseline, MetricBreakdownAnomaly):
        rows = session.scalars(
            select(model).where(model.scope_type == scope_type, model.scope_ref == "stale")
        )
        for row in rows:
            name = f"{model.__name__}:{getattr(row, 'kind', '')}"
            found.setdefault(name, []).append(to_utc(row.bucket))
    return found


@pytest.mark.parametrize("disabled", list(_SWITCHES))
def test_a_disabled_scope_loses_its_window_in_every_pass(
    sync_session: Session, disabled: str
) -> None:
    config, _ = _seed(sync_session, 1)
    settings = sync_session.scalars(select(ProjectAnomalySettings)).one()
    setattr(settings, _SWITCHES[disabled], False)
    _seed_rows(sync_session, config, disabled)

    for recalculate in (
        detect._recalculate_metric_anomalies,
        detect._recalculate_metric_breakdown_anomalies,
    ):
        recalculate(sync_session, config, evaluation_start=_START, evaluation_end=_END)

    left = _stale(sync_session, disabled)
    assert len(left) == 2 + len(MetricBreakdownAnomalyKind)
    assert all(buckets == [_START - _HOUR] for buckets in left.values()), left
    for model in (MetricAnomaly, MetricBreakdownAnomaly):
        scored = set(sync_session.scalars(select(model.scope_type)).all())
        assert set(_SWITCHES) - {disabled} <= scored
