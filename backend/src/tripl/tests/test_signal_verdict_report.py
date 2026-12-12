"""Verdict summary and labelled-signal export (tripl-ffak).

Verdict rows are inserted directly: how they are written is covered by
``test_signal_verdicts``. These tests cover what the report makes of them: the
precision math, the window, the per-scope order, the keyset walk, the anomaly
join and the read gates.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient

from tripl.api.deps import get_current_user
from tripl.main import app
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.signal_triage import SignalTriage
from tripl.models.user import User
from tripl.tests._members import PASSWORD_HASH_PLACEHOLDER, persisted_member_user
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_signal_verdicts import _seed, _Seeded

pytestmark = pytest.mark.asyncio

_NOW = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)


def _hours_ago(hours: int) -> datetime:
    return _NOW - timedelta(hours=hours)


async def _verdict(
    seeded: _Seeded,
    verdict: str,
    *,
    scope: str = "event",
    bucket: datetime | None = None,
    scope_ref: str | None = None,
    scan_config_id: str | None | bool = True,
    reason: str | None = None,
) -> uuid.UUID:
    """Insert one signal_triage row on the seeded project."""
    ids = seeded.ids
    if scope_ref is None:
        scope_ref = ids["event_id"] if scope == "event" else ids["scan_config_id"]
    use_scan = scan_config_id is True
    row_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(
            SignalTriage(
                id=row_id,
                project_id=uuid.UUID(ids["project_id"]),
                scan_config_id=uuid.UUID(ids["scan_config_id"]) if use_scan else None,
                scope_type=scope,
                scope_ref=scope_ref,
                action=verdict,
                bucket=bucket if bucket is not None else _hours_ago(2),
                expected_reason=reason,
            )
        )
        await session.commit()
    return row_id


def _summary_url(seeded: _Seeded) -> str:
    return f"/api/v1/projects/{seeded.slug}/signals/verdict-summary"


def _export_url(seeded: _Seeded) -> str:
    return f"/api/v1/projects/{seeded.slug}/signals/verdicts"


async def _walk(client: AsyncClient, seeded: _Seeded, **params: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(50):
        query = {**params, **({"cursor": cursor} if cursor else {})}
        resp = await client.get(_export_url(seeded), params=query)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        rows.extend(body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            return rows
    raise AssertionError("cursor walk did not end")


# --- summary --------------------------------------------------------------------


async def test_empty_project_gives_zeros(client: AsyncClient) -> None:
    seeded = await _seed(client, "vr-empty")
    resp = await client.get(_summary_url(seeded))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 0
    assert body["precision"] is None
    assert body["scopes"] == [] and body["scopes_total"] == 0
    assert body["counts"] == {
        "expected": 0,
        "tracking_bug": 0,
        "false_positive": 0,
        "real_issue": 0,
    }
    assert body["days"] == 30
    listed = await client.get(_export_url(seeded))
    assert listed.json() == {"items": [], "total": 0, "next_cursor": None}


async def test_precision_math_and_null_precision(client: AsyncClient) -> None:
    seeded = await _seed(client, "vr-precision")
    for hours, kind in enumerate(
        ["real_issue"] * 3 + ["false_positive", "expected", "tracking_bug"]
    ):
        await _verdict(seeded, kind, bucket=_hours_ago(hours + 1))
    body = (await client.get(_summary_url(seeded))).json()
    assert body["total"] == 6
    assert body["counts"] == {
        "expected": 1,
        "tracking_bug": 1,
        "false_positive": 1,
        "real_issue": 3,
    }
    assert body["precision"] == pytest.approx(0.75)

    other = await _seed(client, "vr-no-denominator")
    await _verdict(other, "expected")
    await _verdict(other, "tracking_bug", bucket=_hours_ago(3))
    body = (await client.get(_summary_url(other))).json()
    assert body["total"] == 2
    assert body["precision"] is None
    assert body["scopes"][0]["precision"] is None


async def test_muted_and_acknowledged_rows_are_not_verdicts(client: AsyncClient) -> None:
    seeded = await _seed(client, "vr-not-verdicts")
    await _verdict(seeded, "acknowledged")
    async with TestSessionLocal() as session:
        session.add(
            SignalTriage(
                project_id=uuid.UUID(seeded.ids["project_id"]),
                scan_config_id=uuid.UUID(seeded.ids["scan_config_id"]),
                scope_type="event",
                scope_ref=seeded.ids["event_id"],
                action="muted",
                bucket=None,
            )
        )
        await session.commit()
    await _verdict(seeded, "real_issue", bucket=_hours_ago(4))
    assert (await client.get(_summary_url(seeded))).json()["total"] == 1
    listed = (await client.get(_export_url(seeded))).json()
    assert listed["total"] == 1 and [r["verdict"] for r in listed["items"]] == ["real_issue"]


async def test_window_is_on_the_signal_bucket(client: AsyncClient) -> None:
    seeded = await _seed(client, "vr-window")
    await _verdict(seeded, "real_issue", bucket=_NOW - timedelta(days=2, hours=1))
    await _verdict(seeded, "false_positive", bucket=_NOW - timedelta(days=10))
    await _verdict(seeded, "expected", bucket=_NOW - timedelta(days=40))
    narrow = (await client.get(_summary_url(seeded), params={"days": 3})).json()
    assert narrow["total"] == 1 and narrow["counts"]["real_issue"] == 1
    default = (await client.get(_summary_url(seeded))).json()
    assert default["total"] == 2
    wide = (await client.get(_summary_url(seeded), params={"days": 60})).json()
    assert wide["total"] == 3
    for bad in (0, 366):
        assert (await client.get(_summary_url(seeded), params={"days": bad})).status_code == 422
    assert (await client.get(_summary_url(seeded), params={"scope_limit": 0})).status_code == 422


async def test_scopes_are_worst_first_and_named(client: AsyncClient) -> None:
    seeded = await _seed(client, "vr-scopes")
    # event: 1 real, 2 false positive; project_total: 2 real, 1 false positive;
    # deleted event: 1 real only.
    for hours, kind in ((1, "real_issue"), (2, "false_positive"), (3, "false_positive")):
        await _verdict(seeded, kind, bucket=_hours_ago(hours))
    for hours, kind in ((1, "real_issue"), (2, "real_issue"), (3, "false_positive")):
        await _verdict(seeded, kind, scope="project_total", bucket=_hours_ago(hours))
    ghost = str(uuid.uuid4())
    await _verdict(seeded, "real_issue", scope_ref=ghost)
    body = (await client.get(_summary_url(seeded))).json()
    assert [s["scope_type"] for s in body["scopes"]] == ["event", "project_total", "event"]
    first, second, third = body["scopes"]
    assert first["scope_name"] == "Landing Viewed" and first["precision"] == pytest.approx(1 / 3)
    assert second["scope_name"] == "Project total" and second["precision"] == pytest.approx(2 / 3)
    assert third["scope_ref"] == ghost and third["scope_name"] is None
    assert body["scopes_total"] == 3

    limited = (await client.get(_summary_url(seeded), params={"scope_limit": 1})).json()
    assert len(limited["scopes"]) == 1 and limited["scopes_total"] == 3
    assert limited["total"] == body["total"]


async def test_metric_scope_has_no_scan_config(client: AsyncClient) -> None:
    seeded = await _seed(client, "vr-metric")
    metric_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(
            MetricDefinition(
                id=metric_id,
                project_id=uuid.UUID(seeded.ids["project_id"]),
                name="orders_per_day",
                display_name="Orders per day",
                kind="sql",
            )
        )
        await session.commit()
    bucket = _hours_ago(5)
    # A client that names a scan config for a metric is normalised to NULL.
    await _verdict(seeded, "real_issue", scope="metric", scope_ref=str(metric_id), bucket=bucket)
    async with TestSessionLocal() as session:
        session.add(
            MetricAnomaly(
                scan_config_id=None,
                scope_type="metric",
                scope_ref=str(metric_id),
                bucket=bucket,
                actual_count=7.5,
                expected_count=2.5,
                stddev=1,
                z_score=5,
                direction="spike",
            )
        )
        await session.commit()
    summary = (await client.get(_summary_url(seeded))).json()
    assert summary["scopes"][0]["scan_config_id"] is None
    assert summary["scopes"][0]["scope_name"] == "Orders per day"
    row = (await client.get(_export_url(seeded))).json()["items"][0]
    assert row["scan_config_id"] is None and row["scope_name"] == "Orders per day"
    assert (row["actual_value"], row["expected_value"], row["direction"]) == (7.5, 2.5, "spike")


# --- export ---------------------------------------------------------------------


async def test_export_row_carries_anomaly_values_until_they_are_gone(client: AsyncClient) -> None:
    seeded = await _seed(client, "vr-values")
    bucket = _hours_ago(6)
    async with TestSessionLocal() as session:
        session.add(
            MetricAnomaly(
                scan_config_id=uuid.UUID(seeded.ids["scan_config_id"]),
                scope_type="event",
                scope_ref=seeded.ids["event_id"],
                event_id=uuid.UUID(seeded.ids["event_id"]),
                bucket=bucket,
                actual_count=480,
                expected_count=120,
                stddev=10,
                z_score=9,
                direction="spike",
            )
        )
        await session.commit()
    row_id = await _verdict(seeded, "expected", bucket=bucket, reason="campaign")
    await _verdict(seeded, "false_positive", bucket=_hours_ago(7))
    rows = (await client.get(_export_url(seeded))).json()["items"]
    # Oldest bucket first: the one with no stored anomaly row, then the joined one.
    assert [r["verdict"] for r in rows] == ["false_positive", "expected"]
    gone, joined = rows
    assert gone["actual_value"] is None and gone["expected_value"] is None
    assert gone["direction"] is None and gone["z_score"] is None
    assert joined["id"] == str(row_id)
    assert (joined["actual_value"], joined["expected_value"]) == (480, 120)
    assert (joined["direction"], joined["z_score"]) == ("spike", 9)
    assert joined["expected_reason"] == "campaign"
    assert joined["scope_name"] == "Landing Viewed" and joined["decided_at"]


async def test_cursor_walk_serves_every_row_once_including_ties(client: AsyncClient) -> None:
    seeded = await _seed(client, "vr-walk")
    tied = _hours_ago(3)
    expected_ids: set[str] = set()
    for index in range(7):
        # Three rows share one bucket, so the page seam falls inside a tie.
        bucket = tied if index < 3 else _hours_ago(10 - index)
        kind = ["real_issue", "false_positive", "expected", "tracking_bug"][index % 4]
        row = await _verdict(
            seeded, kind, bucket=bucket, scope_ref=str(uuid.uuid4()), scope="event"
        )
        expected_ids.add(str(row))
    rows = await _walk(client, seeded, limit=2)
    assert len(rows) == 7 and {r["id"] for r in rows} == expected_ids
    buckets = [r["bucket"] for r in rows]
    assert buckets == sorted(buckets)
    first = (await client.get(_export_url(seeded), params={"limit": 2})).json()
    assert first["total"] == 7 and len(first["items"]) == 2 and first["next_cursor"]
    last = (await client.get(_export_url(seeded), params={"limit": 200})).json()
    assert last["next_cursor"] is None


async def test_export_filters(client: AsyncClient) -> None:
    seeded = await _seed(client, "vr-filters")
    await _verdict(seeded, "real_issue", bucket=_hours_ago(30))
    await _verdict(seeded, "false_positive", bucket=_hours_ago(20))
    await _verdict(seeded, "false_positive", scope="project_total", bucket=_hours_ago(10))
    by_verdict = await client.get(
        _export_url(seeded), params=[("verdict", "false_positive"), ("verdict", "expected")]
    )
    assert by_verdict.json()["total"] == 2
    by_scope = await client.get(_export_url(seeded), params={"scope_type": "project_total"})
    assert by_scope.json()["total"] == 1
    window = await client.get(
        _export_url(seeded),
        params={"from": _hours_ago(25).isoformat(), "to": _hours_ago(15).isoformat()},
    )
    assert [r["verdict"] for r in window.json()["items"]] == ["false_positive"]
    assert (
        await client.get(_export_url(seeded), params={"verdict": "acknowledged"})
    ).status_code == 422
    assert (await client.get(_export_url(seeded), params={"limit": 201})).status_code == 422


async def test_bad_cursor_is_422(client: AsyncClient) -> None:
    seeded = await _seed(client, "vr-cursor")
    for cursor in ("not-a-cursor", "dmVyZGljdDF8eHx5"):
        resp = await client.get(_export_url(seeded), params={"cursor": cursor})
        assert resp.status_code == 422, resp.text


# --- gates ----------------------------------------------------------------------


def _as(user: User) -> None:
    async def _override() -> User:
        return user

    app.dependency_overrides[get_current_user] = _override


async def test_viewer_reads_and_non_member_gets_404(client: AsyncClient) -> None:
    seeded = await _seed(client, "vr-gates")
    await _verdict(seeded, "real_issue")
    viewer = await persisted_member_user(uuid.UUID(seeded.ids["project_id"]), role="viewer")
    _as(viewer)
    try:
        statuses = [
            (await client.get(_summary_url(seeded))).status_code,
            (await client.get(_export_url(seeded))).status_code,
        ]
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert statuses == [200, 200]

    async with TestSessionLocal() as session:
        outsider = User(
            id=uuid.uuid4(),
            email=f"outsider-{uuid.uuid4().hex[:8]}@example.com",
            name="Outsider",
            password_hash=PASSWORD_HASH_PLACEHOLDER,
        )
        session.add(outsider)
        await session.commit()
    _as(outsider)
    try:
        statuses = [
            (await client.get(_summary_url(seeded))).status_code,
            (await client.get(_export_url(seeded))).status_code,
        ]
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert statuses == [404, 404]


async def test_api_keys_and_anonymous(client: AsyncClient, anon_client: AsyncClient) -> None:
    seeded = await _seed(client, "vr-keys")
    other = await _seed(client, "vr-keys-other")
    await _verdict(seeded, "real_issue")

    async def issue(**payload: str) -> dict[str, str]:
        resp = await client.post("/api/v1/me/api-keys", json={"name": "agent", **payload})
        assert resp.status_code == 201, resp.text
        return {"Authorization": f"Bearer {resp.json()['token']}"}

    read_key = await issue(scope="read")
    fenced = await issue(scope="read", project_slug=seeded.slug)
    for url in (_summary_url(seeded), _export_url(seeded)):
        assert (await anon_client.get(url, headers=read_key)).status_code == 200
        assert (await anon_client.get(url, headers=fenced)).status_code == 200
    anon_client.cookies.clear()
    for url in (_summary_url(seeded), _export_url(seeded)):
        assert (await anon_client.get(url)).status_code == 401
    for url in (_summary_url(other), _export_url(other)):
        denied = await anon_client.get(url, headers=fenced)
        assert denied.status_code == 404
