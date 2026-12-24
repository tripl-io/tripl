"""Helpers for the HTTP tests of the detector settings dry run (tripl-1m41)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.anomaly_settings_dry_run_job import AnomalySettingsDryRunJob
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import AnomalyDryRunStatus
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.services.anomaly_settings_dry_run_service import overrides_fingerprint
from tripl.services.project_anomaly_settings_service import DRY_RUN_KNOBS
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.tasks.metrics import dry_run

SETTINGS = {
    "anomaly_detection_enabled": True,
    "sigma_threshold": 3.0,
    "min_expected_count": 10,
    "baseline_window_buckets": 14,
    "min_history_buckets": 7,
}


def base_url(slug: str) -> str:
    return f"/api/v1/projects/{slug}/anomaly-settings"


async def make_project(
    client: AsyncClient, slug: str, *, detection: bool = True, scan: bool = True
) -> uuid.UUID:
    """A project with detection settings and (optionally) one hourly scan."""
    resp = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert resp.status_code == 201, resp.text
    # A new project has detection on; ``detection=False`` is an admin turning it off.
    body = SETTINGS if detection else {"anomaly_detection_enabled": False}
    patched = await client.patch(base_url(slug), json=body)
    assert patched.status_code == 200, patched.text
    async with TestSessionLocal() as session:
        project_id = await session.scalar(select(Project.id).where(Project.slug == slug))
        assert project_id is not None
        if scan:
            source = DataSource(
                id=uuid.uuid4(),
                name=f"DS {slug}",
                db_type="clickhouse",
                host="localhost",
                port=8123,
                database_name="default",
                username="default",
                password_encrypted="",
            )
            session.add(source)
            await session.flush()
            session.add(
                ScanConfig(
                    id=uuid.uuid4(),
                    data_source_id=source.id,
                    project_id=project_id,
                    name="Scan",
                    base_query="SELECT 1",
                    time_column="time",
                    cardinality_threshold=100,
                    interval="1h",
                )
            )
            await session.commit()
    return project_id


@pytest.fixture
def delays(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the broker publish: the job ids the API tried to queue."""
    sent: list[str] = []
    monkeypatch.setattr(
        dry_run.run_anomaly_settings_dry_run, "delay", lambda job_id: sent.append(job_id)
    )
    return sent


async def add_job(
    project_id: uuid.UUID,
    *,
    status: str = AnomalyDryRunStatus.completed.value,
    saved: dict[str, Any] | None = None,
    signals: list[dict[str, object]] | None = None,
    created_at: datetime | None = None,
    **columns: Any,
) -> uuid.UUID:
    """A job row as the worker leaves it, with the settings snapshot of the project."""
    async with TestSessionLocal() as session:
        knobs = saved or {
            "sigma_threshold": SETTINGS["sigma_threshold"],
            "min_expected_count": SETTINGS["min_expected_count"],
            "baseline_window_buckets": SETTINGS["baseline_window_buckets"],
            "min_history_buckets": SETTINGS["min_history_buckets"],
            "detect_project_total": True,
            "detect_event_types": True,
            "detect_events": True,
            "detect_metrics": True,
        }
        assert set(knobs) == set(DRY_RUN_KNOBS)
        now = datetime.now(UTC)
        job = AnomalySettingsDryRunJob(
            project_id=project_id,
            weeks=2,
            window_start=now - timedelta(weeks=2),
            window_end=now,
            saved_settings=knobs,
            draft_settings={**knobs, "sigma_threshold": 6.0},
            overrides_fingerprint=await overrides_fingerprint(session, project_id),
            status=status,
            signals=signals,
            **columns,
        )
        if created_at is not None:
            job.created_at = created_at
        session.add(job)
        await session.commit()
        return job.id


def signal(
    index: int,
    *,
    change: str = "disappeared",
    scope_type: str = "project_total",
    scope_ref: str = "ref",
    planned: bool = False,
    verdict: str | None = None,
) -> dict[str, object]:
    """One stored differing signal; ``index`` orders them newest first."""
    bucket = datetime(2026, 12, 1, tzinfo=UTC) + timedelta(hours=index)
    return {
        "change": change,
        "scan_config_id": None,
        "scope_type": scope_type,
        "scope_ref": scope_ref,
        "bucket": bucket.isoformat(),
        "direction": "spike",
        "actual_count": 100.0 + index,
        "expected_count": 50.0,
        "z_score": 5.0,
        "detector_kind": "phase",
        "planned": planned,
        "planned_event_id": None,
        "verdict": verdict,
    }


def summary(**overrides: Any) -> dict[str, object]:
    """A finished run's summary with nothing in it but the shape."""
    now = datetime.now(UTC)
    base: dict[str, object] = {
        "weeks": 2,
        "window_start": (now - timedelta(weeks=2)).isoformat(),
        "window_end": now.isoformat(),
        "ignore_overrides": False,
        "signals_saved": 4,
        "signals_draft": 1,
        "appeared": 0,
        "disappeared": 3,
        "by_scope_type": {
            "project_total": {"saved": 4, "draft": 1, "appeared": 0, "disappeared": 3}
        },
        "planned": {"saved": 0, "draft": 0, "appeared": 0, "disappeared": 0},
        "verdicts": {
            "appeared": {},
            "disappeared": {"false_positive": 2, "real_issue": 1},
        },
        "scopes_total": 5,
        "scopes_scored": 5,
        "scopes_unscored": 0,
        "partial_reason": None,
        "signals_truncated": 0,
        "stored_signals_reference": 7,
        "history_short": [],
    }
    return {**base, **overrides}
