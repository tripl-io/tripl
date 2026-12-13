"""Starting a detector settings dry run: validation, permissions, the one-per-project cap."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from tripl.main import app
from tripl.models.anomaly_settings_dry_run_job import AnomalySettingsDryRunJob
from tripl.models.audit_log import AuditLog
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.tests._anomaly_dry_run_api_support import base_url, delays, make_project  # noqa: F401
from tripl.tests._members import add_member_by_slug
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.tasks.metrics import dry_run

URL = "/dry-runs"


def _post(client: AsyncClient, slug: str, body: dict[str, object]):  # type: ignore[no-untyped-def]
    return client.post(base_url(slug) + URL, json=body)


async def _settings_row() -> tuple[object, ...]:
    async with TestSessionLocal() as session:
        row = (await session.scalars(select(ProjectAnomalySettings))).one()
        return (
            row.sigma_threshold,
            row.min_expected_count,
            row.baseline_window_buckets,
            row.min_history_buckets,
            row.detect_events,
            row.updated_at if hasattr(row, "updated_at") else None,
        )


@pytest.mark.asyncio
async def test_a_valid_draft_queues_a_job_and_saves_nothing(
    client: AsyncClient,
    delays: list[str],  # noqa: F811
) -> None:
    await make_project(client, "dry-ok")
    before = await _settings_row()

    resp = await _post(client, "dry-ok", {"draft": {"sigma_threshold": 6.0}, "weeks": 4})

    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["status"] == "pending"
    assert body["weeks"] == 4
    assert body["queue_position"] == 0
    assert body["stale"] is False
    assert body["saved_settings"]["sigma_threshold"] == 3.0
    assert body["draft_settings"]["sigma_threshold"] == 6.0
    assert delays == [body["id"]]
    # The draft is on the job row only.
    assert await _settings_row() == before
    async with TestSessionLocal() as session:
        audited = await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == "anomaly_settings.dry_run")
        )
        assert audited == 1


@pytest.mark.asyncio
async def test_the_default_window_is_two_weeks(
    client: AsyncClient,
    delays: list[str],  # noqa: F811
) -> None:
    await make_project(client, "dry-default")
    resp = await _post(client, "dry-default", {"draft": {"detect_events": False}})
    assert resp.status_code == 202
    assert resp.json()["weeks"] == 2


@pytest.mark.asyncio
async def test_detection_off_is_refused(client: AsyncClient, delays: list[str]) -> None:  # noqa: F811
    await make_project(client, "dry-off", detection=False)
    resp = await _post(client, "dry-off", {"draft": {"sigma_threshold": 6.0}})
    assert resp.status_code == 422
    assert "off" in resp.json()["detail"]
    assert delays == []


@pytest.mark.asyncio
async def test_a_project_without_a_scan_interval_is_refused(
    client: AsyncClient,
    delays: list[str],  # noqa: F811
) -> None:
    await make_project(client, "dry-noscan", scan=False)
    resp = await _post(client, "dry-noscan", {"draft": {"sigma_threshold": 6.0}})
    assert resp.status_code == 422
    assert "scan" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_a_draft_equal_to_the_saved_settings_is_refused_unless_overrides_are_ignored(
    client: AsyncClient,
    delays: list[str],  # noqa: F811
) -> None:
    await make_project(client, "dry-same")

    same = await _post(client, "dry-same", {"draft": {"sigma_threshold": 3.0}})
    empty = await _post(client, "dry-same", {"draft": {}})
    ignoring = await _post(client, "dry-same", {"draft": {}, "ignore_overrides": True})

    assert same.status_code == 422
    assert empty.status_code == 422
    assert ignoring.status_code == 202
    assert ignoring.json()["ignore_overrides"] is True


@pytest.mark.asyncio
async def test_the_checks_of_a_real_save_apply_to_the_draft(
    client: AsyncClient,
    delays: list[str],  # noqa: F811
) -> None:
    await make_project(client, "dry-checks")

    incoherent = await _post(
        client, "dry-checks", {"draft": {"min_history_buckets": 99, "baseline_window_buckets": 10}}
    )
    too_small = await _post(client, "dry-checks", {"draft": {"sigma_threshold": 0.01}})
    bad_weeks = await _post(client, "dry-checks", {"draft": {"sigma_threshold": 6}, "weeks": 3})
    bad_floor = await _post(client, "dry-checks", {"draft": {"min_expected_count": -1}})

    assert incoherent.status_code == 422
    assert "min_history_buckets" in incoherent.json()["detail"]
    assert too_small.status_code == 422
    assert bad_weeks.status_code == 422
    assert bad_floor.status_code == 422
    # The same patch is refused by the real save.
    saved = await client.patch(
        base_url("dry-checks"), json={"min_history_buckets": 99, "baseline_window_buckets": 10}
    )
    assert saved.status_code == 422
    assert delays == []


@pytest.mark.asyncio
async def test_a_second_request_gets_409_with_the_running_jobs_id(
    client: AsyncClient,
    delays: list[str],  # noqa: F811
) -> None:
    await make_project(client, "dry-busy")
    first = await _post(client, "dry-busy", {"draft": {"sigma_threshold": 6.0}})
    second = await _post(client, "dry-busy", {"draft": {"sigma_threshold": 7.0}})

    assert first.status_code == 202
    assert second.status_code == 409
    assert second.json()["detail"]["job_id"] == first.json()["id"]
    async with TestSessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(AnomalySettingsDryRunJob)) == 1


@pytest.mark.asyncio
async def test_a_broker_outage_fails_the_job_instead_of_leaving_it_pending(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_project(client, "dry-broker")

    def down(_job_id: str) -> None:
        raise ConnectionError("broker down")

    monkeypatch.setattr(dry_run.run_anomaly_settings_dry_run, "delay", down)
    resp = await _post(client, "dry-broker", {"draft": {"sigma_threshold": 6.0}})

    assert resp.status_code == 202
    assert resp.json()["status"] == "failed"
    assert "broker" in resp.json()["error_message"]
    # A failed job frees the project for the next try.
    monkeypatch.setattr(dry_run.run_anomaly_settings_dry_run, "delay", lambda _id: None)
    again = await _post(client, "dry-broker", {"draft": {"sigma_threshold": 6.0}})
    assert again.status_code == 202


@pytest.mark.asyncio
async def test_a_viewer_cannot_start_or_cancel_but_can_read(
    client: AsyncClient,
    delays: list[str],  # noqa: F811
) -> None:
    await make_project(client, "dry-viewer")
    started = await _post(client, "dry-viewer", {"draft": {"sigma_threshold": 6.0}})
    job_id = started.json()["id"]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as viewer:
        registered = await viewer.post(
            "/api/v1/auth/register",
            json={"email": "viewer@example.com", "password": "Password123!", "name": "Viewer"},
        )
        assert registered.status_code == 201, registered.text
        await add_member_by_slug("dry-viewer", "viewer@example.com", "viewer")

        refused = await _post(viewer, "dry-viewer", {"draft": {"sigma_threshold": 7.0}})
        cancel = await viewer.post(f"{base_url('dry-viewer')}{URL}/{job_id}/cancel")
        read = await viewer.get(f"{base_url('dry-viewer')}{URL}/{job_id}")

    assert refused.status_code == 403
    assert cancel.status_code == 403
    assert read.status_code == 200


@pytest.mark.asyncio
async def test_a_read_scope_key_cannot_start_or_cancel(
    anon_client: AsyncClient,
    client: AsyncClient,
    delays: list[str],  # noqa: F811
) -> None:
    await make_project(client, "dry-key")
    started = await _post(client, "dry-key", {"draft": {"sigma_threshold": 6.0}})
    job_id = started.json()["id"]
    issued = await client.post("/api/v1/me/api-keys", json={"name": "agent", "scope": "read"})
    headers = {"Authorization": f"Bearer {issued.json()['token']}"}

    post = await anon_client.post(
        base_url("dry-key") + URL, json={"draft": {"sigma_threshold": 7.0}}, headers=headers
    )
    cancel = await anon_client.post(f"{base_url('dry-key')}{URL}/{job_id}/cancel", headers=headers)
    read = await anon_client.get(f"{base_url('dry-key')}{URL}/{job_id}", headers=headers)

    assert post.status_code == 403
    assert cancel.status_code == 403
    assert read.status_code == 200
