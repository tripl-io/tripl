"""Each scan of a dry run is scored from its own history start, as live detection does."""

import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from tripl.core.intervals import get_interval
from tripl.models.domain_enums import AnomalyDryRunStatus
from tripl.models.scan_config import ScanConfig
from tripl.tests._anomaly_dry_run_support import (
    EVAL_END,
    LIVE_COUNTS,
    add_job,
    make_factory,
    run_job,
)
from tripl.tests.test_detect_scoring_parity import _seed
from tripl.worker.tasks.metrics import dry_run
from tripl.worker.tasks.metrics.detect import volume_history_from

_EDITED = EVAL_END - timedelta(days=2)
# (interval, when it was last changed) of the scans beside the fixture's hourly one.
_OTHERS: list[tuple[str, datetime | None]] = [("1h", _EDITED), ("1d", None), ("1w", None)]


def _add_scan(like: ScanConfig, name: str, interval: str, changed: datetime | None) -> ScanConfig:
    return ScanConfig(
        id=uuid.uuid4(),
        data_source_id=like.data_source_id,
        project_id=like.project_id,
        name=name,
        base_query=like.base_query,
        time_column="time",
        cardinality_threshold=100,
        interval=interval,
        interval_changed_at=changed,
    )


@pytest.mark.parametrize("order", [(0, 1, 2, 3), (1, 2, 3, 0), (2, 3, 0, 1), (3, 0, 1, 2)])
def test_every_scan_reads_from_its_own_history_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, order: tuple[int, ...]
) -> None:
    """Scans are scored in name order; ``order`` puts each of them last in turn."""
    seen: dict[tuple[uuid.UUID, int], tuple[datetime, datetime, object]] = {}
    real = dry_run.score_volume_scope

    def spy(session, **kwargs):  # type: ignore[no-untyped-def]
        key = (kwargs["scan_config_id"], kwargs["settings"].baseline_window_buckets)
        seen[key] = (kwargs["history_from"], kwargs["evaluation_start"], kwargs["settings"])
        return real(session, **kwargs)

    monkeypatch.setattr(dry_run, "score_volume_scope", spy)
    for factory in make_factory(tmp_path / "scans.db"):
        with factory() as session:
            main = _seed(session).config
            main.name = f"{order[0]} scan"
            others = [
                _add_scan(main, f"{place} scan", interval, changed)
                for place, (interval, changed) in zip(order[1:], _OTHERS, strict=True)
            ]
            session.add_all(others)
            session.commit()
            # A deeper baseline than the saved one, so the two sides differ too.
            job_id = add_job(session, main.project_id, draft={"baseline_window_buckets": 2000}).id
        job = run_job(factory, job_id)

    assert job.status == AnomalyDryRunStatus.completed.value, job.error_message
    configs = {config.id: config for config in (main, *others)}
    assert {config_id for config_id, _ in seen} == set(configs)
    assert len(seen) == 2 * len(configs)
    for (config_id, _), (history_from, evaluation_start, settings) in seen.items():
        config = configs[config_id]
        assert history_from == volume_history_from(
            config,
            settings,  # type: ignore[arg-type]
            interval=get_interval(config.interval or "").delta,
            evaluation_start=evaluation_start,
        )


@pytest.mark.parametrize("name", ["A before", "Z after"])
def test_a_recently_edited_scan_leaves_the_other_scans_signals_alone(
    tmp_path: Path, name: str
) -> None:
    for factory in make_factory(tmp_path / "edited.db"):
        with factory() as session:
            main = _seed(session).config
            session.add(_add_scan(main, name, "1h", _EDITED))
            session.commit()
            job_id = add_job(session, main.project_id).id
        job = run_job(factory, job_id)

    assert job.result_summary is not None, job.error_message
    by_scope = job.result_summary["by_scope_type"]
    assert {scope: row["saved"] for scope, row in by_scope.items()} == LIVE_COUNTS
