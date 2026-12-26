"""The card an inbox action answers with, whichever route and whatever its age."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import event

from tripl.services.alerting import alerting_deliveries
from tripl.tests._alert_world import _inbox_item, _seed_inbox_delivery, _seed_inbox_fixture
from tripl.tests.conftest import engine

RECENT = timedelta(hours=2)
AGED = timedelta(days=45)


async def _project_with_incidents(
    client: AsyncClient, slug: str, ages: list[tuple[timedelta, ...]]
) -> list[uuid.UUID]:
    """One incident per entry, with one delivery at each of its ages."""
    created = await client.post(
        "/api/v1/projects", json={"name": slug, "slug": slug, "description": ""}
    )
    project_id = uuid.UUID(created.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    now = datetime.now(UTC)
    group_ids = []
    for deliveries in ages:
        group_id = uuid.uuid4()
        scope_ref = str(uuid.uuid4())
        for age in deliveries:
            await _seed_inbox_delivery(
                project_id,
                scan_config_id=scan_config_id,
                destination_id=destination_id,
                rule_id=rule_ids[0],
                created_at=now - age,
                items=[
                    _inbox_item(
                        scope_type="event",
                        scope_ref=scope_ref,
                        bucket=now - age,
                        percent_delta=100.0,
                        correlation_group_id=group_id,
                    )
                ],
            )
        group_ids.append(group_id)
    return group_ids


async def _act(client: AsyncClient, slug: str, group_ids: list[uuid.UUID]) -> list[dict[str, Any]]:
    resp = await client.post(
        f"/api/v1/projects/{slug}/alert-inbox/bulk-actions",
        json={"correlation_group_ids": [str(gid) for gid in group_ids], "action": "acknowledge"},
    )
    assert resp.status_code == 200, resp.text
    groups: list[dict[str, Any]] = resp.json()["groups"]
    return groups


@pytest.mark.parametrize(
    ("ages", "items_on_card", "items_in_history"),
    [
        pytest.param((RECENT,), 1, 1, id="recent"),
        pytest.param((AGED, AGED + RECENT), 2, 2, id="aged"),
        pytest.param((RECENT, AGED), 1, 2, id="both"),
    ],
)
async def test_single_and_bulk_answer_with_the_same_card(
    client: AsyncClient, ages: tuple[timedelta, ...], items_on_card: int, items_in_history: int
) -> None:
    slug = "card-parity"
    [group_id] = await _project_with_incidents(client, slug, [ages])
    url = f"/api/v1/projects/{slug}/alert-inbox/{group_id}"

    resp = await client.post(f"{url}/actions", json={"action": "acknowledge"})
    assert resp.status_code == 200, resp.text
    single = resp.json()["group"]
    [bulk] = await _act(client, slug, [group_id])

    # The second click moved the stamp; nothing else may differ.
    assert {**bulk, "acted_at": None} == {**single, "acted_at": None}
    assert bulk["item_count"] == items_on_card
    assert (await client.get(url)).json()["item_count"] == items_in_history


async def test_aged_incidents_are_read_in_one_query_with_a_budget_each(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    ages = [tuple(AGED + timedelta(hours=group * 10 + n) for n in range(3)) for group in range(4)]
    group_ids = await _project_with_incidents(client, "card-aged", ages)
    monkeypatch.setattr(alerting_deliveries, "INBOX_MAX_SOURCE_ITEMS", 2)

    card_reads: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if "alert_delivery_items" in statement and "JOIN scan_configs" in statement:
            card_reads.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        groups = await _act(client, "card-aged", group_ids)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)

    assert [group["correlation_group_id"] for group in groups] == [str(gid) for gid in group_ids]
    assert [group["item_count"] for group in groups] == [2, 2, 2, 2]
    # The windowed read, then one read for every aged incident together.
    assert len(card_reads) == 2


async def test_only_the_single_card_is_missing_as_a_404(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The delivery rows can be deleted between the commit and the rebuild."""
    slug = "card-gone"
    group_ids = await _project_with_incidents(client, slug, [(RECENT,), (RECENT,)])
    load = alerting_deliveries._load_inbox_source_rows

    async def without_first(*args: Any, **kwargs: Any) -> Any:
        source = await load(*args, **kwargs)
        rows = [row for row in source.rows if row[0].correlation_group_id != group_ids[0]]
        return alerting_deliveries.InboxSourceRows(rows=rows, truncated_at=None)

    async def nothing(*_args: Any, **_kwargs: Any) -> dict[uuid.UUID, Any]:
        return {}

    monkeypatch.setattr(alerting_deliveries, "_load_inbox_source_rows", without_first)
    monkeypatch.setattr(alerting_deliveries, "_load_unwindowed_group_rows", nothing)

    resp = await client.post(
        f"/api/v1/projects/{slug}/alert-inbox/{group_ids[0]}/actions",
        json={"action": "acknowledge"},
    )
    assert resp.status_code == 404
    groups = await _act(client, slug, group_ids)
    assert [group["correlation_group_id"] for group in groups] == [str(group_ids[1])]
    assert str(group_ids[0]) in caplog.text
