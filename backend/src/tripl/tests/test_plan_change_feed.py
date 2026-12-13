"""The plan change feed: opt-in, queueing on merge, and the guarded send."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

import tripl.worker.celery_app  # noqa: F401  (registers the tasks first)
from tripl.crypto import encrypt_value
from tripl.main import app
from tripl.models import Base
from tripl.models.alert_delivery import AlertDeliveryStatus
from tripl.models.alert_destination import AlertDestination
from tripl.models.plan_change_delivery import PlanChangeDelivery
from tripl.models.plan_revision import PlanRevision
from tripl.models.project import Project
from tripl.services.plan_change_feed_service import enqueue_merge_changelog
from tripl.tests.conftest import TestSessionLocal, engine
from tripl.worker.tasks import plan_change_feed as feed
from tripl.worker.tasks.plan_change_feed import send_plan_change_delivery

SLACK_URL = "https://hooks.slack.com/services/T000/B000/XXX"
WEBHOOK_URL = "https://hooks.example.com/plan"
BASE = "/api/v1/projects/feed/alert-destinations"


# --- opt-in through the API ------------------------------------------------


async def _project(client: AsyncClient) -> None:
    resp = await client.post("/api/v1/projects", json={"name": "Feed", "slug": "feed"})
    assert resp.status_code == 201, resp.text


@pytest.mark.asyncio
async def test_opt_in_is_off_by_default_and_toggles_on_slack_and_webhook(
    client: AsyncClient,
) -> None:
    await _project(client)
    slack = await client.post(BASE, json={"type": "slack", "name": "s", "webhook_url": SLACK_URL})
    assert slack.status_code == 201, slack.text
    assert slack.json()["plan_changes_enabled"] is False

    on = await client.patch(f"{BASE}/{slack.json()['id']}", json={"plan_changes_enabled": True})
    assert on.status_code == 200, on.text
    assert on.json()["plan_changes_enabled"] is True
    listed = await client.get(BASE)
    assert [row["plan_changes_enabled"] for row in listed.json()] == [True]

    hook = await client.post(
        BASE,
        json={
            "type": "webhook",
            "name": "w",
            "target_url": WEBHOOK_URL,
            "plan_changes_enabled": True,
        },
    )
    assert hook.status_code == 201, hook.text
    assert hook.json()["plan_changes_enabled"] is True

    # A NOT NULL column: an explicit null is refused.
    null = await client.patch(f"{BASE}/{slack.json()['id']}", json={"plan_changes_enabled": None})
    assert null.status_code == 422


@pytest.mark.asyncio
async def test_opt_in_on_an_unsupported_type_is_422(client: AsyncClient) -> None:
    await _project(client)
    refused = await client.post(
        BASE,
        json={
            "type": "telegram",
            "name": "t",
            "bot_token": "123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
            "chat_id": "-100123",
            "plan_changes_enabled": True,
        },
    )
    assert refused.status_code == 422, refused.text
    assert "Slack or webhook" in refused.text

    created = await client.post(
        BASE,
        json={
            "type": "telegram",
            "name": "t",
            "bot_token": "123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
            "chat_id": "-100123",
        },
    )
    assert created.status_code == 201, created.text
    patched = await client.patch(
        f"{BASE}/{created.json()['id']}", json={"plan_changes_enabled": True}
    )
    assert patched.status_code == 422, patched.text
    # Switching it off on any type stays allowed.
    off = await client.patch(f"{BASE}/{created.json()['id']}", json={"plan_changes_enabled": False})
    assert off.status_code == 200


@pytest.mark.asyncio
async def test_a_read_only_key_cannot_change_the_opt_in(client: AsyncClient) -> None:
    await _project(client)
    slack = await client.post(BASE, json={"type": "slack", "name": "s", "webhook_url": SLACK_URL})
    key = await client.post("/api/v1/me/api-keys", json={"name": "agent", "scope": "read"})
    headers = {"Authorization": f"Bearer {key.json()['token']}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as other:
        denied = await other.patch(
            f"{BASE}/{slack.json()['id']}", json={"plan_changes_enabled": True}, headers=headers
        )
        created = await other.post(
            BASE,
            json={"type": "slack", "name": "x", "webhook_url": SLACK_URL},
            headers=headers,
        )
    assert denied.status_code == 403
    assert created.status_code == 403


# --- queueing --------------------------------------------------------------


def _payload(*event_names: str) -> dict[str, Any]:
    return {
        "snapshot_version": 2,
        "event_types": [{"name": "billing", "display_name": "Billing", "field_definitions": []}],
        "events": [
            {"name": name, "event_type_name": "billing", "status": "planned"}
            for name in event_names
        ],
    }


class _Dispatched:
    def __init__(self) -> None:
        self.ids: list[str] = []


@pytest.fixture
def dispatched(monkeypatch: pytest.MonkeyPatch) -> _Dispatched:
    seen = _Dispatched()
    monkeypatch.setattr(send_plan_change_delivery, "delay", lambda i: seen.ids.append(i))
    return seen


async def _seed_queue_fixture(client: AsyncClient) -> dict[str, Any]:
    await _project(client)

    async def make(kind: str, name: str, **extra: Any) -> str:
        body: dict[str, Any] = {"type": kind, "name": name, **extra}
        if kind == "slack":
            body["webhook_url"] = SLACK_URL
        else:
            body["target_url"] = WEBHOOK_URL
        resp = await client.post(BASE, json=body)
        assert resp.status_code == 201, resp.text
        return str(resp.json()["id"])

    ids = {
        "opted_slack": await make("slack", "a", plan_changes_enabled=True),
        "opted_hook": await make("webhook", "b", plan_changes_enabled=True),
        "not_opted": await make("slack", "c"),
        "disabled": await make("webhook", "d", plan_changes_enabled=True, enabled=False),
    }
    rev = await client.post("/api/v1/projects/feed/revisions", json={"summary": "m"})
    project = await client.get("/api/v1/projects/feed")
    ids["revision"] = rev.json()["id"]
    ids["project"] = project.json()["id"]
    return ids


async def _enqueue(ids: dict[str, Any], *, before: dict[str, Any], after: dict[str, Any]) -> int:
    return await enqueue_merge_changelog(
        engine,
        project_id=uuid.UUID(ids["project"]),
        revision_id=uuid.UUID(ids["revision"]),
        branch_id=uuid.uuid4(),
        branch_name="rename *things*",
        author_id=None,
        actor_id=None,
        before_payload=before,
        after_payload=after,
    )


@pytest.mark.asyncio
async def test_only_opted_in_enabled_destinations_get_a_row(
    client: AsyncClient, dispatched: _Dispatched
) -> None:
    ids = await _seed_queue_fixture(client)

    sent = await _enqueue(ids, before=_payload("a"), after=_payload("a", "b"))

    assert sent == 2
    async with TestSessionLocal() as session:
        rows = (await session.scalars(select(PlanChangeDelivery))).all()
    assert {str(r.destination_id) for r in rows} == {ids["opted_slack"], ids["opted_hook"]}
    assert all(r.status == AlertDeliveryStatus.pending.value for r in rows)
    assert sorted(dispatched.ids) == sorted(str(r.id) for r in rows)
    changelog = rows[0].changelog
    assert changelog["branch_name"] == "rename *things*"
    assert [item["name"] for item in changelog["items"]] == ["b"]


@pytest.mark.asyncio
async def test_queueing_twice_for_one_merge_inserts_and_dispatches_nothing_new(
    client: AsyncClient, dispatched: _Dispatched
) -> None:
    ids = await _seed_queue_fixture(client)

    first = await _enqueue(ids, before=_payload("a"), after=_payload("a", "b"))
    second = await _enqueue(ids, before=_payload("a"), after=_payload("a", "b"))

    assert (first, second) == (2, 0)
    assert len(dispatched.ids) == 2
    async with TestSessionLocal() as session:
        assert len((await session.scalars(select(PlanChangeDelivery))).all()) == 2


@pytest.mark.asyncio
async def test_an_empty_diff_queues_nothing(client: AsyncClient, dispatched: _Dispatched) -> None:
    ids = await _seed_queue_fixture(client)
    assert await _enqueue(ids, before=_payload("a"), after=_payload("a")) == 0
    assert dispatched.ids == []


@pytest.mark.asyncio
async def test_a_demo_project_queues_nothing(client: AsyncClient, dispatched: _Dispatched) -> None:
    ids = await _seed_queue_fixture(client)
    async with TestSessionLocal() as session:
        project = await session.get(Project, uuid.UUID(ids["project"]))
        assert project is not None
        project.is_demo = True
        await session.commit()

    assert await _enqueue(ids, before=_payload("a"), after=_payload("a", "b")) == 0
    assert dispatched.ids == []


@pytest.mark.asyncio
async def test_a_destination_of_another_project_is_never_reached(
    client: AsyncClient, dispatched: _Dispatched
) -> None:
    ids = await _seed_queue_fixture(client)
    other = await client.post("/api/v1/projects", json={"name": "Other", "slug": "other"})
    assert other.status_code == 201
    stray = await client.post(
        "/api/v1/projects/other/alert-destinations",
        json={"type": "slack", "name": "z", "webhook_url": SLACK_URL, "plan_changes_enabled": True},
    )
    assert stray.status_code == 201

    await _enqueue(ids, before=_payload("a"), after=_payload("a", "b"))

    async with TestSessionLocal() as session:
        reached = {
            str(r.destination_id) for r in (await session.scalars(select(PlanChangeDelivery))).all()
        }
    assert stray.json()["id"] not in reached


@pytest.mark.asyncio
async def test_merging_a_branch_queues_its_renames_and_additions(
    client: AsyncClient, dispatched: _Dispatched
) -> None:
    from tripl.tests.test_plan_branches import _approve_and_merge, _create_branch, _seed_plan

    slug = "feed-merge"
    event_type_id = await _seed_plan(client, slug)
    old = await client.post(
        f"/api/v1/projects/{slug}/events", json={"event_type_id": event_type_id, "name": "old_name"}
    )
    assert old.status_code == 201, old.text
    destination = await client.post(
        f"/api/v1/projects/{slug}/alert-destinations",
        json={
            "type": "webhook",
            "name": "w",
            "target_url": WEBHOOK_URL,
            "plan_changes_enabled": True,
        },
    )
    assert destination.status_code == 201, destination.text
    branch_id = await _create_branch(client, slug)
    renamed = await client.patch(
        f"/api/v1/projects/{slug}/events/{await _copy_of(old.json()['id'], branch_id)}"
        f"?branch={branch_id}",
        json={"name": "new_name"},
    )
    assert renamed.status_code == 200, renamed.text
    branch_types = await client.get(f"/api/v1/projects/{slug}/event-types?branch={branch_id}")
    assert branch_types.status_code == 200, branch_types.text
    added = await client.post(
        f"/api/v1/projects/{slug}/events?branch={branch_id}",
        json={"event_type_id": branch_types.json()[0]["id"], "name": "fresh"},
    )
    assert added.status_code == 201, added.text

    merged = await _approve_and_merge(client, slug, branch_id)
    assert merged.status_code == 200, merged.text

    async with TestSessionLocal() as session:
        [row] = (await session.scalars(select(PlanChangeDelivery))).all()
    assert str(row.destination_id) == destination.json()["id"]
    kinds = {(i["kind"], i["name"], i["previous_name"]) for i in row.changelog["items"]}
    assert kinds == {("renamed", "new_name", "old_name"), ("added", "fresh", None)}
    assert dispatched.ids == [str(row.id)]


async def _copy_of(main_event_id: str, branch_id: str) -> str:
    from tripl.models.event import Event

    async with TestSessionLocal() as session:
        copy = await session.scalar(
            select(Event.id).where(
                Event.origin_id == uuid.UUID(main_event_id),
                Event.branch_id == uuid.UUID(branch_id),
            )
        )
    assert copy is not None
    return str(copy)


# --- sending ---------------------------------------------------------------


@pytest.fixture
def sync_factory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[sessionmaker[Session]]:
    sync_engine = create_engine(f"sqlite:///{tmp_path / 'feed.db'}")
    Base.metadata.create_all(sync_engine)
    factory = sessionmaker(sync_engine, expire_on_commit=False)
    monkeypatch.setattr(feed, "_get_sync_session", factory)
    try:
        yield factory
    finally:
        sync_engine.dispose()


class _Posts:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any], dict[str, str] | None]] = []
        self.error: Exception | None = None

    def __call__(
        self, url: str, body: dict[str, Any], headers: dict[str, str] | None = None
    ) -> None:
        if self.error is not None:
            raise self.error
        self.calls.append((url, body, headers))


@pytest.fixture
def posts(monkeypatch: pytest.MonkeyPatch) -> _Posts:
    recorded = _Posts()
    monkeypatch.setattr("tripl.worker.tasks.alerts._post_json", recorded)
    monkeypatch.setattr(feed, "_reject_private_target", lambda url, *, field: None)
    return recorded


def _delivery(
    factory: sessionmaker[Session],
    *,
    kind: str = "webhook",
    is_demo: bool = False,
    plan_changes_enabled: bool = True,
    target_url: str = WEBHOOK_URL,
    claimed: bool = False,
) -> uuid.UUID:
    project = Project(
        id=uuid.uuid4(), name="Checkout", slug=f"c-{uuid.uuid4().hex[:8]}", is_demo=is_demo
    )
    destination = AlertDestination(
        id=uuid.uuid4(),
        project_id=project.id,
        type=kind,
        name="d",
        enabled=True,
        plan_changes_enabled=plan_changes_enabled,
        webhook_url_encrypted=encrypt_value(SLACK_URL) if kind == "slack" else None,
        target_url_encrypted=encrypt_value(target_url) if kind == "webhook" else None,
        webhook_header_name="X-Secret" if kind == "webhook" else None,
        webhook_header_value_encrypted=encrypt_value("s3cret") if kind == "webhook" else None,
    )
    revision = PlanRevision(id=uuid.uuid4(), project_id=project.id, summary="m", payload={})
    row = PlanChangeDelivery(
        id=uuid.uuid4(),
        project_id=project.id,
        revision_id=revision.id,
        destination_id=destination.id,
        claimed_at=datetime.now(UTC) if claimed else None,
        changelog={
            "items": [
                {"entity_type": "event", "kind": "added", "name": "<!channel>", "parent": "p"}
            ],
            "summary": {"added": 1},
            "branch_name": "b",
            "author": None,
            "merged_by": "Ann",
        },
    )
    with factory() as session:
        session.add_all([project, destination, revision])
        session.flush()
        session.add(row)
        session.commit()
    return row.id


def _row(factory: sessionmaker[Session], row_id: uuid.UUID) -> PlanChangeDelivery:
    with factory() as session:
        row = session.get(PlanChangeDelivery, row_id)
        assert row is not None
        return row


def test_webhook_items_are_capped_and_the_total_reported(
    sync_factory: sessionmaker[Session], posts: _Posts, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(feed, "WEBHOOK_MAX_ITEMS", 0)
    row_id = _delivery(sync_factory)
    assert send_plan_change_delivery.run(str(row_id))["status"] == "sent"
    [(_, body, _)] = posts.calls
    assert body["items"] == []
    assert (body["items_total"], body["items_truncated"]) == (1, True)


def test_webhook_gets_the_changelog_with_the_idempotency_key_and_secret_header(
    sync_factory: sessionmaker[Session], posts: _Posts
) -> None:
    row_id = _delivery(sync_factory)

    assert send_plan_change_delivery.run(str(row_id))["status"] == "sent"

    [(url, body, headers)] = posts.calls
    row = _row(sync_factory, row_id)
    assert url == WEBHOOK_URL
    assert headers == {"X-Secret": "s3cret"}
    assert body["event"] == "plan_changes"
    assert body["idempotency_key"] == f"{row.revision_id}:{row.destination_id}"
    assert "<!channel>" not in body["markdown"]
    assert len(body["markdown"]) <= feed.WEBHOOK_MARKDOWN_MAX_CHARS
    assert row.status == AlertDeliveryStatus.sent.value
    assert row.sent_at is not None and row.claimed_at is None

    # Celery redelivering the task sends nothing more.
    assert send_plan_change_delivery.run(str(row_id))["status"] == "sent"
    assert len(posts.calls) == 1


def test_slack_gets_a_short_escaped_message(
    sync_factory: sessionmaker[Session], posts: _Posts
) -> None:
    row_id = _delivery(sync_factory, kind="slack")

    assert send_plan_change_delivery.run(str(row_id))["status"] == "sent"

    [(url, body, _)] = posts.calls
    assert url == SLACK_URL
    assert body["mrkdwn"] is True
    assert "<!channel>" not in body["text"]
    assert "&lt;!channel&gt;" in body["text"]
    assert len(body["text"]) <= 3000


def test_a_private_target_is_refused_and_nothing_is_sent(
    sync_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded = _Posts()
    monkeypatch.setattr("tripl.worker.tasks.alerts._post_json", recorded)
    row_id = _delivery(sync_factory, target_url="https://169.254.169.254/latest")

    result = send_plan_change_delivery.run(str(row_id))

    assert result["status"] == "failed"
    assert recorded.calls == []
    row = _row(sync_factory, row_id)
    assert row.status == AlertDeliveryStatus.failed.value and row.error_message


def test_a_transient_error_is_retried_then_given_up_on(
    sync_factory: sessionmaker[Session], posts: _Posts, monkeypatch: pytest.MonkeyPatch
) -> None:
    retries: list[dict[str, Any]] = []
    monkeypatch.setattr(
        send_plan_change_delivery, "apply_async", lambda **kwargs: retries.append(kwargs)
    )
    posts.error = RuntimeError("Connection refused")
    row_id = _delivery(sync_factory)

    assert send_plan_change_delivery.run(str(row_id))["status"] == "retrying"
    row = _row(sync_factory, row_id)
    assert (row.status, row.attempts, row.claimed_at) == ("pending", 1, None)
    assert len(retries) == 1 and retries[0]["countdown"] > 0

    # The third failed attempt is final.
    with sync_factory() as session:
        stored = session.get(PlanChangeDelivery, row_id)
        assert stored is not None
        stored.attempts = feed.MAX_ATTEMPTS - 1
        session.commit()
    assert send_plan_change_delivery.run(str(row_id))["status"] == "failed"
    assert len(retries) == 1


def test_http_429_and_5xx_are_retried(
    sync_factory: sessionmaker[Session], posts: _Posts, monkeypatch: pytest.MonkeyPatch
) -> None:
    retries: list[Any] = []
    monkeypatch.setattr(send_plan_change_delivery, "apply_async", lambda **k: retries.append(k))
    for text in ("HTTP 429 from https://hooks.example.com/x", "HTTP 503 from https://x.example/y"):
        posts.error = RuntimeError(text)
        row_id = _delivery(sync_factory)
        assert send_plan_change_delivery.run(str(row_id))["status"] == "retrying"
    assert len(retries) == 2


def test_a_non_transient_error_fails_without_retry(
    sync_factory: sessionmaker[Session], posts: _Posts, monkeypatch: pytest.MonkeyPatch
) -> None:
    retries: list[Any] = []
    monkeypatch.setattr(send_plan_change_delivery, "apply_async", lambda **k: retries.append(k))
    posts.error = RuntimeError("HTTP 400 bad request")
    row_id = _delivery(sync_factory)

    assert send_plan_change_delivery.run(str(row_id))["status"] == "failed"
    assert retries == []


def test_a_claimed_row_is_left_to_its_holder(
    sync_factory: sessionmaker[Session], posts: _Posts
) -> None:
    row_id = _delivery(sync_factory, claimed=True)
    assert send_plan_change_delivery.run(str(row_id))["status"] == "skipped"
    assert posts.calls == []


def test_a_destination_that_opted_out_since_the_merge_gets_nothing(
    sync_factory: sessionmaker[Session], posts: _Posts
) -> None:
    row_id = _delivery(sync_factory, plan_changes_enabled=False)
    assert send_plan_change_delivery.run(str(row_id))["status"] == "failed"
    assert posts.calls == []


def test_a_demo_project_never_sends(sync_factory: sessionmaker[Session], posts: _Posts) -> None:
    row_id = _delivery(sync_factory, is_demo=True)
    assert send_plan_change_delivery.run(str(row_id))["status"] == "failed"
    assert posts.calls == []
