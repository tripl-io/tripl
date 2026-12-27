"""Worker-side notification producers (#259): signals, lifecycle findings, branch merge.

The signal source is driven through ``produce_notifications(session, "signals",
config)`` against a file-backed SQLite database, with the two "open signal"
readers it shares with alert dispatch replaced by fixed anomaly rows — which
signals are open is ``metrics.signals``' business and has its own suite; what
is pinned here is who hears about them: event and event-type watchers, catalog
metric watchers, never a non-member or a muted watcher, never a triaged signal,
one notification per anomaly per subscriber, the 6h throttle, and that a
failure never escapes. The lifecycle source gets the same treatment, plus the
``check_lifecycle_findings`` hand-off. The ``branch_merged`` / ``branch_approved``
hooks and the merge re-keying a branch-only event's watchers onto main are
exercised through the API.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.data_source import DataSource
from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricKind,
    MetricStatus,
    ScanInterval,
)
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.notification import Notification
from tripl.models.organization import DEFAULT_ORG_ID, OrganizationMember
from tripl.models.plan_branch_reviewer import PlanBranchReviewer
from tripl.models.project import Project
from tripl.models.project_member import ProjectMember
from tripl.models.scan_config import ScanConfig
from tripl.models.signal_triage import SignalTriage
from tripl.models.subscription import Subscription
from tripl.models.user import User
from tripl.services.notifications import notification_service, subscription_service
from tripl.tests._event_comments import _create_on_branch, _event_id
from tripl.tests._members import add_member_by_slug
from tripl.tests._plan_branches import _approve_and_merge, _create_branch, _seed_plan
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.tasks import lifecycle, notification_producers
from tripl.worker.tasks.lifecycle import LifecycleSweepStats
from tripl.worker.tasks.metrics import signals as metric_signals

BUCKET = datetime(2026, 9, 27, 9, tzinfo=UTC)


@dataclass(frozen=True)
class World:
    project_id: uuid.UUID
    config_id: uuid.UUID
    type_id: uuid.UUID
    event_id: uuid.UUID
    metric_id: uuid.UUID
    anna: uuid.UUID  # watches the event
    oleg: uuid.UUID  # watches the event type (an owner)
    ivan: uuid.UUID  # watches the event, muted
    gone: uuid.UUID  # watches the event, not a member any more
    mia: uuid.UUID  # watches the metric


def _user(session: Session, email: str, name: str) -> uuid.UUID:
    user = User(id=uuid.uuid4(), email=email, name=name, password_hash="x")
    session.add(user)
    session.flush()
    return user.id


def _watch(
    session: Session,
    world_project: uuid.UUID,
    user_id: uuid.UUID,
    entity_type: str,
    entity_id: uuid.UUID,
    *,
    muted: bool = False,
    reason: str = "manual",
) -> None:
    session.add(
        Subscription(
            user_id=user_id,
            project_id=world_project,
            entity_type=entity_type,
            entity_id=entity_id,
            reasons=[reason],
            muted=muted,
        )
    )


def _world(session: Session) -> World:
    project = Project(id=uuid.uuid4(), name="Shop", slug="shop")
    data_source = DataSource(
        id=uuid.uuid4(),
        name="DS",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    session.add_all([project, data_source])
    session.flush()
    config = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=data_source.id,
        project_id=project.id,
        name="Scan",
        base_query="SELECT time, event_name FROM events",
        time_column="time",
        cardinality_threshold=100,
        interval="1h",
    )
    event_type = EventType(id=uuid.uuid4(), project_id=project.id, name="page", display_name="Page")
    session.add_all([config, event_type])
    session.flush()
    event = Event(
        id=uuid.uuid4(), project_id=project.id, event_type_id=event_type.id, name="page_view"
    )
    session.add(event)
    anna = _user(session, "anna@example.com", "Anna")
    oleg = _user(session, "oleg@example.com", "Oleg")
    ivan = _user(session, "ivan@example.com", "Ivan")
    gone = _user(session, "gone@example.com", "Gone")
    mia = _user(session, "mia@example.com", "Mia")
    for member in (anna, oleg, ivan, mia):
        # A row counts only for a member of the project's organization.
        session.add(
            OrganizationMember(organization_id=DEFAULT_ORG_ID, user_id=member, role="member")
        )
        session.add(ProjectMember(project_id=project.id, user_id=member, role="editor"))
    metric = MetricDefinition(
        id=uuid.uuid4(),
        project_id=project.id,
        name="conv",
        display_name="Conversions",
        kind=MetricKind.fact.value,
        aggregation=MetricAggregation.count.value,
        composition=MetricComposition.single.value,
        config={},
        interval="1h",
        status=MetricStatus.active.value,
    )
    session.add(metric)
    session.flush()
    _watch(session, project.id, anna, "event", event.id, reason="author")
    _watch(session, project.id, oleg, "event_type", event_type.id, reason="owner")
    _watch(session, project.id, ivan, "event", event.id, muted=True)
    _watch(session, project.id, gone, "event", event.id)
    _watch(session, project.id, mia, "metric", metric.id)
    session.commit()
    return World(
        project_id=project.id,
        config_id=config.id,
        type_id=event_type.id,
        event_id=event.id,
        metric_id=metric.id,
        anna=anna,
        oleg=oleg,
        ivan=ivan,
        gone=gone,
        mia=mia,
    )


def _anomaly(
    session: Session,
    world: World,
    scope_type: str,
    *,
    bucket: datetime = BUCKET,
) -> MetricAnomaly:
    scope_ref = {
        "event": str(world.event_id),
        "event_type": str(world.type_id),
        "metric": str(world.metric_id),
        "project_total": str(world.config_id),
    }[scope_type]
    row = MetricAnomaly(
        id=uuid.uuid4(),
        scan_config_id=None if scope_type == "metric" else world.config_id,
        scope_type=scope_type,
        scope_ref=scope_ref,
        event_id=world.event_id if scope_type == "event" else None,
        event_type_id=world.type_id if scope_type in ("event", "event_type") else None,
        bucket=bucket,
        actual_count=12,
        expected_count=40,
        stddev=4,
        z_score=-7,
        direction="drop",
    )
    session.add(row)
    session.commit()
    return row


@pytest.fixture
def open_signals(monkeypatch: pytest.MonkeyPatch) -> list[MetricAnomaly]:
    """The anomalies the two "latest active" readers report as open."""
    rows: list[MetricAnomaly] = []

    def _scan(_session: Session, _config: ScanConfig) -> dict[tuple[str, str], MetricAnomaly]:
        return {(str(r.scope_type), r.scope_ref): r for r in rows if r.scope_type != "metric"}

    def _metric(
        _session: Session,
        _project_id: uuid.UUID,
        *_criteria: object,
        confirmation_only: set[uuid.UUID] | None = None,
    ) -> dict[tuple[str, str], MetricAnomaly]:
        return {(str(r.scope_type), r.scope_ref): r for r in rows if r.scope_type == "metric"}

    monkeypatch.setattr(metric_signals, "_get_latest_active_anomalies", _scan)
    monkeypatch.setattr(metric_signals, "_get_active_metric_anomaly_candidates", _metric)
    return rows


def _produce_signals(session: Session, world: World) -> int:
    config = session.get(ScanConfig, world.config_id)
    assert config is not None
    return notification_producers.produce_notifications(session, "signals", config)


def _notes(session: Session, **filters: object) -> list[Notification]:
    stmt = select(Notification).order_by(Notification.created_at, Notification.id)
    for column, value in filters.items():
        stmt = stmt.where(getattr(Notification, column) == value)
    return list(session.execute(stmt).scalars())


# --- signals ----------------------------------------------------------------------------


def test_event_signal_reaches_event_and_type_watchers_only(
    sync_session_factory: sessionmaker[Session], open_signals: list[MetricAnomaly]
) -> None:
    with sync_session_factory() as session:
        world = _world(session)
        open_signals.append(_anomaly(session, world, "event"))

        assert _produce_signals(session, world) == 2

        notes = _notes(session, kind="signal")
        # Anna watches the event, Oleg its type. Ivan muted it, Gone left.
        assert {note.user_id for note in notes} == {world.anna, world.oleg}
        note = notes[0]
        assert note.entity_type == "event"
        assert note.entity_id == world.event_id
        assert note.title == "Signal: drop on page_view"
        assert note.url == (
            f"/o/default/p/shop/monitoring/event/{world.event_id}"
            f"?{notification_producers.SIGNAL_URL_PARAM}=2026-09-27T09:00:00Z"
        )
        assert note.emailed_at is None and note.read_at is None


def test_metric_and_event_type_signals_reach_their_watchers(
    sync_session_factory: sessionmaker[Session], open_signals: list[MetricAnomaly]
) -> None:
    with sync_session_factory() as session:
        world = _world(session)
        open_signals.append(_anomaly(session, world, "metric"))
        open_signals.append(_anomaly(session, world, "event_type"))
        # The project total has nobody watching it.
        open_signals.append(_anomaly(session, world, "project_total"))

        _produce_signals(session, world)

        by_entity = {(n.entity_type, n.user_id) for n in _notes(session, kind="signal")}
        assert by_entity == {("metric", world.mia), ("event_type", world.oleg)}


def test_the_same_anomaly_notifies_once_even_past_the_throttle(
    sync_session_factory: sessionmaker[Session], open_signals: list[MetricAnomaly]
) -> None:
    with sync_session_factory() as session:
        world = _world(session)
        open_signals.append(_anomaly(session, world, "event"))
        _produce_signals(session, world)
        # Age every row past the 6h throttle: the re-scored anomaly is still known.
        session.execute(
            update(Notification).values(created_at=datetime.now(UTC) - timedelta(hours=7))
        )
        session.commit()

        assert _produce_signals(session, world) == 0
        assert len(_notes(session, kind="signal")) == 2


def test_a_pre_upgrade_org_less_url_still_dedupes_the_signal(
    sync_session_factory: sessionmaker[Session], open_signals: list[MetricAnomaly]
) -> None:
    """Rows written before F20 PR8 carry ``/p/{slug}/...``; the first run after
    the upgrade must not re-announce every open signal to their readers."""
    with sync_session_factory() as session:
        world = _world(session)
        open_signals.append(_anomaly(session, world, "event"))
        _produce_signals(session, world)
        notes = _notes(session, kind="signal")
        assert notes and all(note.url.startswith("/o/default/p/shop/") for note in notes)
        # Rewrite them into the pre-upgrade shape, past the 6h throttle.
        for note in notes:
            note.url = note.url.removeprefix("/o/default")
            note.created_at = datetime.now(UTC) - timedelta(hours=7)
        session.commit()

        assert _produce_signals(session, world) == 0
        assert len(_notes(session, kind="signal")) == 2


def test_the_same_anomaly_is_announced_again_after_a_week(
    sync_session_factory: sessionmaker[Session], open_signals: list[MetricAnomaly]
) -> None:
    """The per-anomaly dedup is bounded (``ALREADY_TOLD_WINDOW``): a signal
    still open a week later is worth one more reminder."""
    with sync_session_factory() as session:
        world = _world(session)
        open_signals.append(_anomaly(session, world, "event"))
        _produce_signals(session, world)
        session.execute(
            update(Notification).values(
                created_at=datetime.now(UTC)
                - notification_producers.ALREADY_TOLD_WINDOW
                - timedelta(hours=1)
            )
        )
        session.commit()

        assert _produce_signals(session, world) == 2
        assert len(_notes(session, kind="signal")) == 4


def test_a_new_anomaly_is_throttled_for_six_hours_per_entity(
    sync_session_factory: sessionmaker[Session], open_signals: list[MetricAnomaly]
) -> None:
    with sync_session_factory() as session:
        world = _world(session)
        open_signals.append(_anomaly(session, world, "event"))
        _produce_signals(session, world)

        open_signals.clear()
        open_signals.append(_anomaly(session, world, "event", bucket=BUCKET + timedelta(hours=1)))
        assert _produce_signals(session, world) == 0

        session.execute(
            update(Notification).values(created_at=datetime.now(UTC) - timedelta(hours=7))
        )
        session.commit()
        assert _produce_signals(session, world) == 2
        assert len(_notes(session, kind="signal")) == 4


@pytest.mark.parametrize("action", ["acknowledged", "expected", "false_positive", "muted"])
def test_triaged_signals_never_notify(
    sync_session_factory: sessionmaker[Session], open_signals: list[MetricAnomaly], action: str
) -> None:
    with sync_session_factory() as session:
        world = _world(session)
        anomaly = _anomaly(session, world, "event")
        open_signals.append(anomaly)
        session.add(
            SignalTriage(
                project_id=world.project_id,
                scan_config_id=world.config_id,
                scope_type="event",
                scope_ref=str(world.event_id),
                action=action,
                bucket=None if action == "muted" else BUCKET,
            )
        )
        session.commit()

        assert _produce_signals(session, world) == 0
        assert _notes(session) == []


def test_a_lapsed_mute_no_longer_hides_the_signal(
    sync_session_factory: sessionmaker[Session], open_signals: list[MetricAnomaly]
) -> None:
    with sync_session_factory() as session:
        world = _world(session)
        open_signals.append(_anomaly(session, world, "event"))
        session.add(
            SignalTriage(
                project_id=world.project_id,
                scan_config_id=world.config_id,
                scope_type="event",
                scope_ref=str(world.event_id),
                action="muted",
                bucket=None,
                muted_until=datetime.now(UTC) - timedelta(minutes=1),
            )
        )
        session.commit()

        assert _produce_signals(session, world) == 2


def test_a_failing_producer_never_raises_and_writes_nothing(
    sync_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(*_args: object, **_kwargs: object) -> dict[tuple[str, str], MetricAnomaly]:
        raise RuntimeError("signals unavailable")

    monkeypatch.setattr(metric_signals, "_get_latest_active_anomalies", _boom)
    with sync_session_factory() as session:
        world = _world(session)
        assert _produce_signals(session, world) == 0
        assert _notes(session) == []
        # The session is still usable by the caller afterwards.
        assert session.get(Project, world.project_id) is not None


def test_unknown_source_is_a_no_op(sync_session_factory: sessionmaker[Session]) -> None:
    with sync_session_factory() as session:
        assert notification_producers.produce_notifications(session, "nope", None) == 0


# --- lifecycle findings --------------------------------------------------------------


def test_lifecycle_finding_reaches_event_watchers(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        world = _world(session)

        written = notification_producers.produce_notifications(
            session, "lifecycle", [(world.project_id, world.event_id, "sunset_overdue")]
        )

        assert written == 2
        notes = _notes(session, kind="lifecycle")
        assert {note.user_id for note in notes} == {world.anna, world.oleg}
        assert notes[0].title == "Lifecycle: page_view is past its sunset and still receives data"
        assert notes[0].url == f"/o/default/p/shop/events/detail/{world.event_id}"


def test_the_lifecycle_sweep_hands_its_opened_findings_over(
    sync_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    with sync_session_factory() as session:
        world = _world(session)
    opened = [(world.project_id, world.event_id, "successor_silent")]

    def _compute(_session: Session, *, now: datetime) -> LifecycleSweepStats:
        stats = LifecycleSweepStats(opened=1)
        stats.opened_findings.extend(opened)
        return stats

    seen: list[tuple[str, object]] = []
    monkeypatch.setattr(lifecycle, "compute_lifecycle_findings", _compute)
    monkeypatch.setattr(
        lifecycle,
        "produce_notifications",
        lambda _session, source, subject: seen.append((source, subject)) or 0,
    )

    result = lifecycle.check_lifecycle_findings.run()

    assert result["opened"] == 1
    assert "opened_findings" not in str(result)
    assert seen == [("lifecycle", opened)]


def test_a_failing_producer_never_fails_the_lifecycle_sweep(
    sync_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even a producer that breaks its never-raise contract cannot fail the sweep."""
    with sync_session_factory() as session:
        world = _world(session)

    def _compute(_session: Session, *, now: datetime) -> LifecycleSweepStats:
        stats = LifecycleSweepStats(opened=1)
        stats.opened_findings.append((world.project_id, world.event_id, "sunset_overdue"))
        return stats

    def _boom(_session: Session, _source: str, _subject: object) -> int:
        raise RuntimeError("notifications unavailable")

    monkeypatch.setattr(lifecycle, "compute_lifecycle_findings", _compute)
    monkeypatch.setattr(lifecycle, "produce_notifications", _boom)

    result = lifecycle.check_lifecycle_findings.run()

    assert result["opened"] == 1


# --- branch merged (API) ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_merge_notifies_reviewers_but_not_the_merger(client: AsyncClient) -> None:
    slug = "notify-merge"
    project = await client.post(
        "/api/v1/projects", json={"name": slug, "slug": slug, "description": ""}
    )
    assert project.status_code == 201
    created = await client.post(f"/api/v1/projects/{slug}/branches", json={"name": "feature"})
    assert created.status_code == 201
    branch_id = uuid.UUID(created.json()["id"])

    reviewer_id = uuid.uuid4()
    outsider_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add_all(
            [
                User(
                    id=reviewer_id,
                    email="merge-reviewer@example.com",
                    password_hash="!seed",
                ),
                User(
                    id=outsider_id,
                    email="merge-outsider@example.com",
                    password_hash="!seed",
                ),
            ]
        )
        await session.commit()
    await add_member_by_slug(slug, "merge-reviewer@example.com", "editor")
    async with TestSessionLocal() as session:
        # Seeded directly: this test is about the merge hook, not add_reviewer.
        session.add(PlanBranchReviewer(branch_id=branch_id, user_id=reviewer_id))
        # A reviewer row for someone who is not a project member.
        session.add(PlanBranchReviewer(branch_id=branch_id, user_id=outsider_id))
        await session.commit()

    for action in ("submit", "approve"):
        resp = await client.post(
            f"/api/v1/projects/{slug}/branches/{branch_id}/transition", json={"action": action}
        )
        assert resp.status_code == 200
    merged = await client.post(f"/api/v1/projects/{slug}/branches/{branch_id}/merge")
    assert merged.status_code == 200

    async with TestSessionLocal() as session:
        rows = (
            (
                await session.execute(
                    select(Notification).where(Notification.kind == "branch_merged")
                )
            )
            .scalars()
            .all()
        )
    assert [row.user_id for row in rows] == [reviewer_id]
    assert rows[0].entity_type == "branch"
    assert rows[0].entity_id == branch_id
    assert rows[0].url == f"/o/default/p/{slug}/branches/{branch_id}"
    assert rows[0].title.endswith("merged branch feature into main")

    # The approval reached the same audience as the merge: the reviewer, not
    # the approver (who is also the author here) and not the non-member.
    async with TestSessionLocal() as session:
        approved = (
            (
                await session.execute(
                    select(Notification.user_id).where(Notification.kind == "branch_approved")
                )
            )
            .scalars()
            .all()
        )
    assert approved == [reviewer_id]


# --- subscriptions follow a branch-only event to main ----------------------------------


def test_rekeying_merges_into_an_existing_subscription(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        world = _world(session)
        branch_copy = Event(
            id=uuid.uuid4(),
            project_id=world.project_id,
            event_type_id=world.type_id,
            name="page_view_branch",
        )
        session.add(branch_copy)
        session.flush()
        # Anna watches both rows; Mia only the branch row, muted.
        _watch(session, world.project_id, world.anna, "event", branch_copy.id, reason="commenter")
        _watch(session, world.project_id, world.mia, "event", branch_copy.id, muted=True)
        session.commit()

        subscription_service.rekey_event_subscriptions_sync(
            session, target_by_event_id={branch_copy.id: world.event_id}
        )
        session.commit()

        rows = {
            (row.user_id, row.entity_id): row
            for row in session.execute(select(Subscription)).scalars()
        }
        assert not any(entity_id == branch_copy.id for _user, entity_id in rows)
        anna = rows[(world.anna, world.event_id)]
        assert anna.reasons == ["author", "commenter"]
        assert anna.muted is False
        mia = rows[(world.mia, world.event_id)]
        assert mia.reasons == ["manual"]
        assert mia.muted is True


@pytest.mark.asyncio
async def test_merge_moves_a_branch_only_events_watchers_to_main(client: AsyncClient) -> None:
    slug = "notify-rekey"
    await _seed_plan(client, slug)
    branch_id = await _create_branch(client, slug)
    quiet_id = await _create_on_branch(client, slug, branch_id, "quiet:event")
    talked_id = await _create_on_branch(client, slug, branch_id, "talked:event")
    comment = await client.post(
        f"/api/v1/projects/{slug}/events/{talked_id}/comments", json={"body": "why?"}
    )
    assert comment.status_code == 201, comment.text

    async def _event_subscriptions(event_id: str) -> list[Subscription]:
        async with TestSessionLocal() as session:
            return list(
                (
                    await session.execute(
                        select(Subscription).where(
                            Subscription.entity_type == "event",
                            Subscription.entity_id == uuid.UUID(event_id),
                        )
                    )
                )
                .scalars()
                .all()
            )

    # No main twin yet: the author's watch is kept under the branch rows.
    assert [row.reasons for row in await _event_subscriptions(quiet_id)] == [["author"]]
    assert [row.reasons for row in await _event_subscriptions(talked_id)] == [
        ["author", "commenter"]
    ]

    merged = await _approve_and_merge(client, slug, branch_id)
    assert merged.status_code == 200, merged.text

    for name, branch_row, reasons in (
        ("quiet:event", quiet_id, ["author"]),
        ("talked:event", talked_id, ["author", "commenter"]),
    ):
        main_id = await _event_id(client, slug, name)
        assert main_id != branch_row
        assert await _event_subscriptions(branch_row) == []
        assert [row.reasons for row in await _event_subscriptions(main_id)] == [reasons]


def test_subscriptions_are_independent_of_rule_confirmation(
    sync_session_factory: sessionmaker[Session], open_signals: list[MetricAnomaly]
) -> None:
    with sync_session_factory() as session:
        world = _world(session)
        anomaly = _anomaly(session, world, "event")
        open_signals.append(anomaly)
        anomaly.notification_timing = "unconfirmed"
        assert _produce_signals(session, world) == 2
        anomaly.notification_timing = "next_hour"
        assert _produce_signals(session, world) == 0


def test_scan_signals_notify_composition_metrics_but_not_fact_or_sql(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Scan runs produce metric notifications only for event_composition, not fact/sql."""
    bucket = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=4)
    with sync_session_factory() as session:
        world = _world(session)
        config = session.get_one(ScanConfig, world.config_id)
        sql_metric = MetricDefinition(
            id=uuid.uuid4(),
            project_id=world.project_id,
            name="sql_rev",
            display_name="SQL Revenue",
            kind=MetricKind.sql.value,
            config={},
            interval=ScanInterval.h1.value,
            status=MetricStatus.active.value,
            anomaly_detection_enabled=True,
        )
        comp_metric = MetricDefinition(
            id=uuid.uuid4(),
            project_id=world.project_id,
            name="comp_conv",
            display_name="Composition Conversion",
            kind=MetricKind.event_composition.value,
            composition=MetricComposition.single.value,
            numerator_event_id=world.event_id,
            config={},
            interval=None,
            status=MetricStatus.active.value,
            anomaly_detection_enabled=True,
        )
        session.add_all([sql_metric, comp_metric])
        session.flush()
        _watch(session, world.project_id, world.mia, "metric", sql_metric.id)
        _watch(session, world.project_id, world.mia, "metric", comp_metric.id)
        for metric_id, scan_id in (
            (world.metric_id, None),
            (sql_metric.id, None),
            (comp_metric.id, config.id),
        ):
            session.add(
                MetricValue(
                    id=uuid.uuid4(),
                    metric_definition_id=metric_id,
                    scan_config_id=scan_id,
                    bucket=bucket,
                    value=400.0,
                )
            )
            session.add(
                MetricAnomaly(
                    id=uuid.uuid4(),
                    scan_config_id=None,
                    scope_type="metric",
                    scope_ref=str(metric_id),
                    bucket=bucket,
                    actual_count=400.0,
                    expected_count=20.0,
                    stddev=2.0,
                    z_score=10.0,
                    direction="spike",
                )
            )
        session.commit()

        written = notification_producers.produce_notifications(session, "signals", config)
        assert written == 1
        [note] = _notes(session, kind="signal")
        assert note.user_id == world.mia
        assert note.entity_type == "metric"
        assert note.entity_id == comp_metric.id


def test_metric_signals_source_notifies_watchers_without_any_scan(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Fact and SQL metric watchers get in-app notifications from metric collection."""
    bucket = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=4)
    with sync_session_factory() as session:
        project = Project(id=uuid.uuid4(), name="NoScan", slug="no-scan-notes")
        session.add(project)
        session.flush()
        watcher = _user(session, "watcher@example.com", "Watcher")
        muted_watcher = _user(session, "muted@example.com", "Muted")
        for member in (watcher, muted_watcher):
            session.add(
                OrganizationMember(organization_id=DEFAULT_ORG_ID, user_id=member, role="member")
            )
            session.add(ProjectMember(project_id=project.id, user_id=member, role="editor"))
        fact_metric = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project.id,
            name="fact_rev",
            display_name="Fact Revenue",
            kind=MetricKind.fact.value,
            aggregation=MetricAggregation.count.value,
            composition=MetricComposition.single.value,
            config={},
            interval=ScanInterval.h1.value,
            status=MetricStatus.active.value,
            anomaly_detection_enabled=True,
        )
        sql_metric = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project.id,
            name="sql_rev",
            display_name="SQL Revenue",
            kind=MetricKind.sql.value,
            config={},
            interval=ScanInterval.h1.value,
            status=MetricStatus.active.value,
            anomaly_detection_enabled=True,
        )
        session.add_all([fact_metric, sql_metric])
        session.flush()
        _watch(session, project.id, watcher, "metric", fact_metric.id)
        _watch(session, project.id, muted_watcher, "metric", fact_metric.id, muted=True)
        _watch(session, project.id, watcher, "metric", sql_metric.id)
        for metric_id in (fact_metric.id, sql_metric.id):
            session.add(
                MetricValue(
                    id=uuid.uuid4(),
                    metric_definition_id=metric_id,
                    scan_config_id=None,
                    bucket=bucket,
                    value=400.0,
                )
            )
            session.add(
                MetricAnomaly(
                    id=uuid.uuid4(),
                    scan_config_id=None,
                    scope_type="metric",
                    scope_ref=str(metric_id),
                    bucket=bucket,
                    actual_count=400.0,
                    expected_count=20.0,
                    stddev=2.0,
                    z_score=10.0,
                    direction="spike",
                )
            )
        session.commit()

        batch = notification_producers.MetricSignalBatch(
            project_id=project.id,
            metric_ids=(fact_metric.id, sql_metric.id),
            scored_at=datetime.now(UTC),
        )
        written = notification_producers.produce_notifications(session, "metric_signals", batch)
        assert written == 2
        notes = _notes(session, kind="signal")
        assert {(n.user_id, n.entity_type, n.entity_id) for n in notes} == {
            (watcher, "metric", fact_metric.id),
            (watcher, "metric", sql_metric.id),
        }

        # Collected again: the throttle hides a repeat first, then the bucket on the URL
        # does. A scan run writes the same URL, so what it announced is not repeated either.
        assert notification_producers.produce_notifications(session, "metric_signals", batch) == 0
        for note in notes:
            note.created_at = (
                datetime.now(UTC) - notification_service.SIGNAL_THROTTLE - timedelta(hours=1)
            )
        session.commit()
        assert notification_producers.produce_notifications(session, "metric_signals", batch) == 0
