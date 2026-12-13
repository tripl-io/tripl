"""Reading a dry run: the job, its signal pages, staleness, queue position, cancel."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.anomaly_scope_override import AnomalyScopeOverride
from tripl.models.anomaly_settings_dry_run_job import AnomalySettingsDryRunJob
from tripl.models.domain_enums import AnomalyDryRunStatus
from tripl.tests._anomaly_dry_run_api_support import (
    add_job,
    base_url,
    make_project,
    signal,
    summary,
)
from tripl.tests.conftest import TestSessionLocal

_PENDING = AnomalyDryRunStatus.pending.value
_RUNNING = AnomalyDryRunStatus.running.value


def _url(slug: str, job_id: uuid.UUID, tail: str = "") -> str:
    return f"{base_url(slug)}/dry-runs/{job_id}{tail}"


@pytest.mark.asyncio
async def test_a_finished_job_reads_back_with_its_summary(client: AsyncClient) -> None:
    project_id = await make_project(client, "read-job")
    job_id = await add_job(project_id, result_summary=summary(), signals=[])

    body = (await client.get(_url("read-job", job_id))).json()

    assert body["status"] == "completed"
    assert body["stale"] is False
    assert body["queue_position"] == 0
    assert body["result_summary"]["disappeared"] == 3
    assert body["result_summary"]["verdicts"]["disappeared"]["false_positive"] == 2
    assert body["result_summary"]["verdicts"]["appeared"]["none"] == 0
    assert body["saved_settings"]["detect_events"] is True


@pytest.mark.asyncio
async def test_a_job_of_another_project_is_not_found(client: AsyncClient) -> None:
    mine = await make_project(client, "mine-proj")
    await make_project(client, "other-proj")
    job_id = await add_job(mine, signals=[])

    assert (await client.get(_url("other-proj", job_id))).status_code == 404
    assert (await client.get(_url("mine-proj", uuid.uuid4()))).status_code == 404
    assert (await client.get(_url("other-proj", job_id, "/signals"))).status_code == 404
    assert (await client.post(_url("other-proj", job_id, "/cancel"))).status_code == 404


@pytest.mark.asyncio
async def test_signals_page_with_an_opaque_cursor_and_stay_complete(client: AsyncClient) -> None:
    project_id = await make_project(client, "page-proj")
    rows = [signal(index, scope_ref=f"s{index}") for index in range(5)]
    job_id = await add_job(project_id, signals=rows)

    first = (await client.get(_url("page-proj", job_id, "/signals?limit=2"))).json()
    second = (
        await client.get(
            _url("page-proj", job_id, f"/signals?limit=2&cursor={first['next_cursor']}")
        )
    ).json()
    third = (
        await client.get(
            _url("page-proj", job_id, f"/signals?limit=2&cursor={second['next_cursor']}")
        )
    ).json()

    assert first["total"] == 5
    assert [len(page["items"]) for page in (first, second, third)] == [2, 2, 1]
    assert third["next_cursor"] is None
    seen = [item["scope_ref"] for page in (first, second, third) for item in page["items"]]
    assert seen == [f"s{index}" for index in range(5)]


@pytest.mark.asyncio
async def test_a_bad_cursor_or_limit_is_422(client: AsyncClient) -> None:
    project_id = await make_project(client, "bad-cursor")
    job_id = await add_job(project_id, signals=[signal(0)])

    for query in ("cursor=not-a-cursor", "cursor=", "limit=201", "limit=0", "change=sideways"):
        resp = await client.get(_url("bad-cursor", job_id, f"/signals?{query}"))
        assert resp.status_code == 422, query


@pytest.mark.asyncio
async def test_signals_filter_by_change_verdict_scope_type_and_planned(client: AsyncClient) -> None:
    project_id = await make_project(client, "filters")
    rows = [
        signal(0, change="disappeared", verdict="false_positive"),
        signal(1, change="disappeared", verdict="real_issue", scope_type="event", scope_ref="e"),
        signal(2, change="disappeared", scope_type="metric", scope_ref="m"),
        signal(3, change="appeared", planned=True),
        signal(4, change="appeared"),
    ]
    job_id = await add_job(project_id, signals=rows)

    async def refs(query: str) -> list[int]:
        body = (await client.get(_url("filters", job_id, f"/signals?{query}"))).json()
        return [int(item["actual_count"]) - 100 for item in body["items"]]

    assert await refs("change=appeared") == [3, 4]
    assert await refs("change=disappeared") == [0, 1, 2]
    assert await refs("verdict=false_positive") == [0]
    assert await refs("verdict=real_issue") == [1]
    assert await refs("verdict=none") == [2, 3, 4]
    assert await refs("scope_type=event") == [1]
    assert await refs("planned=true") == [3]
    assert await refs("planned=false&change=appeared") == [4]


@pytest.mark.asyncio
async def test_signals_carry_scope_names(client: AsyncClient) -> None:
    project_id = await make_project(client, "names-proj")
    created = await client.post(
        "/api/v1/projects/names-proj/event-types",
        json={"name": "page_view", "display_name": "Page views"},
    )
    assert created.status_code == 201, created.text
    type_id = created.json()["id"]
    job_id = await add_job(
        project_id,
        signals=[
            signal(0, scope_type="event_type", scope_ref=type_id),
            signal(1, scope_type="project_total", scope_ref="x"),
            signal(2, scope_type="event", scope_ref=str(uuid.uuid4())),
        ],
    )

    items = (await client.get(_url("names-proj", job_id, "/signals"))).json()["items"]

    assert [item["scope_name"] for item in items] == ["Page views", "Project total", None]


@pytest.mark.asyncio
async def test_a_running_job_has_no_signals_yet(client: AsyncClient) -> None:
    project_id = await make_project(client, "running-proj")
    job_id = await add_job(project_id, status=_RUNNING, heartbeat_at=datetime.now(UTC))

    body = (await client.get(_url("running-proj", job_id, "/signals"))).json()

    assert body == {"items": [], "total": 0, "next_cursor": None}


@pytest.mark.asyncio
async def test_a_settings_save_makes_the_job_stale(client: AsyncClient) -> None:
    project_id = await make_project(client, "stale-save")
    job_id = await add_job(project_id, signals=[])
    assert (await client.get(_url("stale-save", job_id))).json()["stale"] is False

    await client.patch(base_url("stale-save"), json={"sigma_threshold": 5.5})

    assert (await client.get(_url("stale-save", job_id))).json()["stale"] is True


@pytest.mark.asyncio
async def test_a_setting_outside_the_preview_does_not_make_the_job_stale(
    client: AsyncClient,
) -> None:
    project_id = await make_project(client, "stale-other")
    job_id = await add_job(project_id, signals=[])

    await client.patch(base_url("stale-other"), json={"recent_signal_window_hours": 12})

    assert (await client.get(_url("stale-other", job_id))).json()["stale"] is False


@pytest.mark.asyncio
async def test_deleting_an_override_makes_the_job_stale_unless_overrides_were_ignored(
    client: AsyncClient,
) -> None:
    project_id = await make_project(client, "stale-override")
    override_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(
            AnomalyScopeOverride(
                id=override_id,
                project_id=project_id,
                scan_config_id=None,
                scope_type="metric",
                scope_ref=str(uuid.uuid4()),
                sigma_threshold=8.0,
                min_expected_count=100,
            )
        )
        await session.commit()
    applied = await add_job(project_id, signals=[])
    ignoring = await add_job(project_id, signals=[], ignore_overrides=True)
    assert (await client.get(_url("stale-override", applied))).json()["stale"] is False

    deleted = await client.delete(f"{base_url('stale-override')}/scope-overrides/{override_id}")
    assert deleted.status_code == 204

    assert (await client.get(_url("stale-override", applied))).json()["stale"] is True
    assert (await client.get(_url("stale-override", ignoring))).json()["stale"] is False


@pytest.mark.asyncio
async def test_queue_position_counts_the_runs_ahead(client: AsyncClient) -> None:
    project_id = await make_project(client, "queue-proj")
    now = datetime.now(UTC)
    running = await add_job(
        project_id, status=_RUNNING, heartbeat_at=now, created_at=now - timedelta(minutes=3)
    )
    first = await add_job(project_id, status=_PENDING, created_at=now - timedelta(minutes=2))
    second = await add_job(project_id, status=_PENDING, created_at=now - timedelta(minutes=1))

    positions = {
        name: (await client.get(_url("queue-proj", job_id))).json()["queue_position"]
        for name, job_id in (("running", running), ("first", first), ("second", second))
    }

    assert positions == {"running": 0, "first": 1, "second": 2}


@pytest.mark.asyncio
async def test_cancelling_a_pending_job_ends_it_at_once(client: AsyncClient) -> None:
    project_id = await make_project(client, "cancel-pending")
    job_id = await add_job(project_id, status=_PENDING)

    body = (await client.post(_url("cancel-pending", job_id, "/cancel"))).json()

    assert body["status"] == "cancelled"
    assert body["completed_at"] is not None


@pytest.mark.asyncio
async def test_cancelling_a_running_job_asks_it_to_stop(client: AsyncClient) -> None:
    project_id = await make_project(client, "cancel-running")
    job_id = await add_job(project_id, status=_RUNNING, heartbeat_at=datetime.now(UTC))

    body = (await client.post(_url("cancel-running", job_id, "/cancel"))).json()

    assert body["status"] == "running"
    assert body["cancel_requested"] is True


@pytest.mark.asyncio
async def test_cancelling_a_finished_job_changes_nothing(client: AsyncClient) -> None:
    project_id = await make_project(client, "cancel-done")
    job_id = await add_job(project_id, signals=[])

    body = (await client.post(_url("cancel-done", job_id, "/cancel"))).json()

    assert body["status"] == "completed"
    assert body["cancel_requested"] is False
    async with TestSessionLocal() as session:
        row = (await session.scalars(select(AnomalySettingsDryRunJob))).one()
        assert row.status == "completed"
