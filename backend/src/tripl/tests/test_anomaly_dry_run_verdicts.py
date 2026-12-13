"""Verdicts on the signals a dry run changes (tripl-1m41)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.metric_definition import MetricDefinition
from tripl.models.signal_triage import SignalTriage
from tripl.tests._anomaly_dry_run_support import run_new_job, seeded_database
from tripl.tests.test_detect_scoring_parity import _Fixture


@pytest.fixture
def seeded(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[sessionmaker[Session], _Fixture]]:
    yield from seeded_database(tmp_path_factory)


def _verdict(
    project_id: uuid.UUID, scan_config_id: uuid.UUID | None, row: dict[str, object], action: str
) -> SignalTriage:
    return SignalTriage(
        id=uuid.uuid4(),
        project_id=project_id,
        scan_config_id=scan_config_id,
        scope_type=row["scope_type"],
        scope_ref=row["scope_ref"],
        action=action,
        bucket=datetime.fromisoformat(str(row["bucket"])),
    )


def test_disappearing_signals_are_tallied_by_their_stored_verdict(seeded) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    project_id = fixture.config.project_id
    config_id = fixture.config.id
    draft = {"sigma_threshold": 30.0}
    first = run_new_job(factory, project_id, draft=draft)
    disappeared = [row for row in first.signals or [] if row["change"] == "disappeared"]
    metric_rows = [row for row in disappeared if row["scope_type"] == "metric"]
    volume_rows = [row for row in disappeared if row["scope_type"] != "metric"]
    assert metric_rows and len(volume_rows) >= 2
    # Nothing was judged yet.
    assert first.result_summary is not None
    assert first.result_summary["verdicts"]["disappeared"] == {"none": len(disappeared)}

    with factory() as session:
        session.add_all(
            [
                _verdict(project_id, config_id, volume_rows[0], "false_positive"),
                _verdict(project_id, config_id, volume_rows[1], "real_issue"),
                # A catalog metric's signals carry a NULL scan config.
                _verdict(project_id, None, metric_rows[0], "false_positive"),
            ]
        )
        session.commit()

    job = run_new_job(factory, project_id, draft=draft)

    assert job.result_summary is not None
    tally = job.result_summary["verdicts"]["disappeared"]
    assert tally["false_positive"] == 2
    assert tally["real_issue"] == 1
    assert tally["none"] == len(disappeared) - 3
    by_key = {
        (row["scope_type"], row["scope_ref"], row["bucket"]): row for row in job.signals or []
    }
    assert (
        by_key[
            (metric_rows[0]["scope_type"], metric_rows[0]["scope_ref"], metric_rows[0]["bucket"])
        ]["verdict"]
        == "false_positive"
    )
    assert (
        by_key[
            (volume_rows[1]["scope_type"], volume_rows[1]["scope_ref"], volume_rows[1]["bucket"])
        ]["verdict"]
        == "real_issue"
    )


def test_a_metric_scope_matches_a_verdict_stored_with_any_scan_config(seeded) -> None:  # type: ignore[no-untyped-def]
    """``metric`` is project-global: the key ignores the scan config a caller names."""
    factory, fixture = seeded
    project_id = fixture.config.project_id
    draft = {"sigma_threshold": 30.0}
    with factory() as session:
        metric_ids = {str(m) for m in session.scalars(select(MetricDefinition.id))}
    first = run_new_job(factory, project_id, draft=draft)
    row = next(r for r in first.signals or [] if r["scope_type"] == "metric")
    assert row["scope_ref"] in metric_ids
    assert row["scan_config_id"] is None


def test_verdict_counts_cover_the_appeared_list_too(seeded) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    job = run_new_job(factory, fixture.config.project_id, draft={"sigma_threshold": 1.5})

    assert job.result_summary is not None
    appeared = job.result_summary["verdicts"]["appeared"]
    assert sum(appeared.values()) == job.result_summary["appeared"] > 0
