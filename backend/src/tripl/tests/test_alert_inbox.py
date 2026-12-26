"""The alert inbox as a triage surface.

A card says WHAT fired and how big it was, an incident a human handled stays
reachable, and an action reports what it actually did.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.alert_correlation_state import AlertCorrelationState
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.anomaly_scope_override import AnomalyScopeOverride
from tripl.models.data_source import DataSource
from tripl.models.event import Event, EventStatus
from tripl.models.event_type import EventType
from tripl.models.project_anomaly_settings import (
    ProjectAnomalySettings,
)
from tripl.models.scan_config import ScanConfig
from tripl.models.user import User
from tripl.tests._alert_world import _inbox_item, _seed_inbox_delivery, _seed_inbox_fixture
from tripl.tests._anomaly_settings import set_anomaly_settings
from tripl.tests.conftest import TestSessionLocal


@pytest.mark.asyncio
async def test_alert_inbox_false_positive_updates_state_and_thresholds(
    client: AsyncClient,
) -> None:
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Inbox Workflow", "slug": "inbox-workflow", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    group_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        event_type = EventType(
            project_id=project_id,
            name="track",
            display_name="Track",
            description="",
        )
        data_source = DataSource(
            name="Warehouse",
            db_type="clickhouse",
            host="localhost",
            port=8123,
            database_name="default",
            username="default",
            password_encrypted="",
        )
        session.add_all([event_type, data_source])
        await session.flush()
        config = ScanConfig(
            project_id=project_id,
            data_source_id=data_source.id,
            event_type_id=event_type.id,
            name="Events",
            base_query="SELECT * FROM events",
            time_column="time",
            interval="1h",
            sigma_threshold=3.0,
            min_expected_count=10,
        )
        destination = AlertDestination(
            project_id=project_id,
            type="slack",
            name="Slack",
            enabled=True,
            webhook_url_encrypted="secret",
        )
        session.add_all([config, destination])
        await session.flush()
        rule = AlertRule(
            destination_id=destination.id,
            name="Rule",
            enabled=True,
            include_project_total=True,
            include_event_types=True,
            include_events=True,
            notify_on_spike=True,
            notify_on_drop=True,
            min_percent_delta=0,
            min_absolute_delta=0,
            min_expected_count=0,
            cooldown_minutes=60,
        )
        await set_anomaly_settings(
            session,
            project_id,
            anomaly_detection_enabled=True,
            sigma_threshold=3.0,
            min_expected_count=10,
        )
        session.add(rule)
        await session.flush()
        delivery = AlertDelivery(
            project_id=project_id,
            scan_config_id=config.id,
            destination_id=destination.id,
            rule_id=rule.id,
            status="sent",
            channel="slack",
            matched_count=2,
        )
        session.add(delivery)
        await session.flush()
        for name in ("purchase", "refund"):
            session.add(
                AlertDeliveryItem(
                    delivery_id=delivery.id,
                    scope_type="event_type",
                    scope_ref=str(event_type.id),
                    scope_name=name,
                    event_type_id=event_type.id,
                    event_id=None,
                    bucket=datetime(2026, 1, 1, tzinfo=UTC),
                    direction="spike",
                    actual_count=20,
                    expected_count=10,
                    absolute_delta=10,
                    percent_delta=100.0,
                    correlation_group_id=group_id,
                )
            )
        await session.commit()
        config_id = config.id

    list_resp = await client.get("/api/v1/projects/inbox-workflow/alert-inbox")
    assert list_resp.status_code == 200
    assert list_resp.json()["total"] == 1

    action_resp = await client.post(
        f"/api/v1/projects/inbox-workflow/alert-inbox/{group_id}/actions",
        json={"action": "false_positive", "note": "Noisy deploy window"},
    )

    assert action_resp.status_code == 200
    # The action reports what it DID alongside the group: two event_type rows
    # collapse to one ratchetable scope, so exactly one override was written.
    assert action_resp.json()["group"]["status"] == "false_positive"
    assert action_resp.json()["overrides_written"] == 1
    async with TestSessionLocal() as session:
        state = await session.scalar(
            select(AlertCorrelationState).where(
                AlertCorrelationState.correlation_group_id == group_id
            )
        )
        assert state is not None
        assert state.false_positive_count == 1
        # The ratchet is per scope now: the scan keeps the sensitivity the
        # operator gave it and the dismissed event type gets its own override.
        config = await session.get(ScanConfig, config_id)
        assert config is not None
        assert config.sigma_threshold == 3.0
        assert config.min_expected_count == 10
        override = await session.scalar(
            select(AnomalyScopeOverride).where(AnomalyScopeOverride.scan_config_id == config_id)
        )
        assert override is not None
        assert override.scope_type == "event_type"
        assert override.sigma_threshold == 3.5
        assert override.min_expected_count == 15

    # A second action carrying no note must not erase the first one's. The
    # assignment was unconditional, so every follow-up action silently wiped the
    # note written with the previous one.
    await client.post(
        f"/api/v1/projects/inbox-workflow/alert-inbox/{group_id}/actions",
        json={"action": "acknowledge"},
    )
    async with TestSessionLocal() as session:
        state = await session.scalar(
            select(AlertCorrelationState).where(
                AlertCorrelationState.correlation_group_id == group_id
            )
        )
        assert state is not None
        assert state.status == "acknowledged"
        assert state.note == "Noisy deploy window"

    # An explicit new note still replaces it.
    await client.post(
        f"/api/v1/projects/inbox-workflow/alert-inbox/{group_id}/actions",
        json={"action": "resolve", "note": "Rolled back"},
    )
    async with TestSessionLocal() as session:
        state = await session.scalar(
            select(AlertCorrelationState).where(
                AlertCorrelationState.correlation_group_id == group_id
            )
        )
        assert state is not None
        assert state.note == "Rolled back"


@pytest.mark.asyncio
async def test_alert_inbox_false_positive_ratchets_only_the_marked_scope(
    client: AsyncClient,
) -> None:
    """One "false positive" click tightens the scope it was clicked on — and
    nothing else.

    The ratchet used to raise ``sigma_threshold`` / ``min_expected_count`` on the
    project's monitoring settings AND on every scan the group touched, so
    dismissing one noisy event made the detector stricter on every other event,
    event type, project total and catalog metric in the project. Per-scope
    correlation groups made that button easy to reach, so the
    blast radius had to shrink to the scope that was actually dismissed.
    """
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Scoped Ratchet", "slug": "scoped-ratchet", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    group_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        event_type = EventType(
            project_id=project_id,
            name="track",
            display_name="Track",
            description="",
        )
        data_source = DataSource(
            name="Warehouse",
            db_type="clickhouse",
            host="localhost",
            port=8123,
            database_name="default",
            username="default",
            password_encrypted="",
        )
        session.add_all([event_type, data_source])
        await session.flush()
        noisy = Event(
            project_id=project_id,
            event_type_id=event_type.id,
            name="noisy_event",
            description="",
            status=EventStatus.implemented.value,
        )
        quiet = Event(
            project_id=project_id,
            event_type_id=event_type.id,
            name="quiet_event",
            description="",
            status=EventStatus.implemented.value,
        )
        config = ScanConfig(
            project_id=project_id,
            data_source_id=data_source.id,
            event_type_id=event_type.id,
            name="Events",
            base_query="SELECT * FROM events",
            time_column="time",
            interval="1h",
            sigma_threshold=3.0,
            min_expected_count=10,
        )
        destination = AlertDestination(
            project_id=project_id,
            type="slack",
            name="Slack",
            enabled=True,
            webhook_url_encrypted="secret",
        )
        session.add_all([noisy, quiet, config, destination])
        await session.flush()
        rule = AlertRule(
            destination_id=destination.id,
            name="Rule",
            enabled=True,
            include_events=True,
            notify_on_spike=True,
            notify_on_drop=True,
            min_percent_delta=0,
            min_absolute_delta=0,
            min_expected_count=0,
            cooldown_minutes=60,
        )
        await set_anomaly_settings(
            session,
            project_id,
            anomaly_detection_enabled=True,
            sigma_threshold=3.0,
            min_expected_count=10,
        )
        session.add(rule)
        await session.flush()
        delivery = AlertDelivery(
            project_id=project_id,
            scan_config_id=config.id,
            destination_id=destination.id,
            rule_id=rule.id,
            status="sent",
            channel="slack",
            matched_count=1,
        )
        session.add(delivery)
        await session.flush()
        session.add(
            AlertDeliveryItem(
                delivery_id=delivery.id,
                scope_type="event",
                scope_ref=str(noisy.id),
                scope_name="noisy_event",
                event_type_id=None,
                event_id=noisy.id,
                bucket=datetime(2026, 1, 1, tzinfo=UTC),
                direction="spike",
                actual_count=20,
                expected_count=10,
                absolute_delta=10,
                percent_delta=100.0,
                correlation_group_id=group_id,
            )
        )
        await session.commit()
        config_id = config.id
        noisy_id = noisy.id
        quiet_id = quiet.id

    action_resp = await client.post(
        f"/api/v1/projects/scoped-ratchet/alert-inbox/{group_id}/actions",
        json={"action": "false_positive"},
    )
    assert action_resp.status_code == 200

    async with TestSessionLocal() as session:
        overrides = list(
            (
                await session.execute(
                    select(AnomalyScopeOverride).where(
                        AnomalyScopeOverride.project_id == project_id
                    )
                )
            ).scalars()
        )
        # Exactly one override, on the dismissed scope, keyed the way the
        # anomaly keys itself.
        assert len(overrides) == 1
        override = overrides[0]
        assert override.scan_config_id == config_id
        assert override.scope_type == "event"
        assert override.scope_ref == str(noisy_id)
        assert override.scope_ref != str(quiet_id)
        assert override.sigma_threshold == 3.5
        assert override.min_expected_count == 15
        assert override.false_positive_count == 1

        # The project-wide knobs the ratchet used to move are untouched, so
        # every other scope keeps the sensitivity the operator chose.
        project_settings = await session.scalar(
            select(ProjectAnomalySettings).where(ProjectAnomalySettings.project_id == project_id)
        )
        assert project_settings is not None
        assert project_settings.sigma_threshold == 3.0
        assert project_settings.min_expected_count == 10
        config = await session.get(ScanConfig, config_id)
        assert config is not None
        assert config.sigma_threshold == 3.0
        assert config.min_expected_count == 10

    # A second click on the same group ratchets the SAME row further rather
    # than stacking duplicates.
    await client.post(
        f"/api/v1/projects/scoped-ratchet/alert-inbox/{group_id}/actions",
        json={"action": "false_positive"},
    )
    async with TestSessionLocal() as session:
        overrides = list(
            (
                await session.execute(
                    select(AnomalyScopeOverride).where(
                        AnomalyScopeOverride.project_id == project_id
                    )
                )
            ).scalars()
        )
        assert len(overrides) == 1
        assert overrides[0].sigma_threshold == 4.0
        assert overrides[0].min_expected_count == 20
        assert overrides[0].false_positive_count == 2


def _drop_tz(value: datetime) -> datetime:
    """Compare timestamps regardless of tzinfo.

    ``TimestampMixin`` uses a plain ``DateTime(timezone=True)`` and SQLite hands
    those back NAIVE, so a seeded aware timestamp and the one the API echoes back
    after the round trip cannot be compared directly. Everything is UTC.
    """
    return value.replace(tzinfo=None)


@pytest.mark.asyncio
async def test_inbox_group_reports_magnitude_scope_types_and_rules(client: AsyncClient) -> None:
    """Two firings of one scope were near-identical cards: status, item count and
    names, but never what fired or how big it was."""
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Inbox Magnitude", "slug": "inbox-magnitude", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(
        project_id, rule_names=("Volume rule", "Release rule")
    )
    group_id = uuid.uuid4()
    now = datetime.now(UTC)
    first_at = now - timedelta(days=3)
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=first_at,
        items=[
            _inbox_item(
                scope_type="event",
                bucket=now - timedelta(days=3),
                percent_delta=120.0,
                correlation_group_id=group_id,
            )
        ],
    )
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[1],
        created_at=now - timedelta(hours=1),
        items=[
            _inbox_item(
                scope_type="release_regression",
                bucket=now - timedelta(hours=1),
                percent_delta=-42.5,
                actual_count=3,
                expected_count=8,
                correlation_group_id=group_id,
            )
        ],
    )

    resp = await client.get("/api/v1/projects/inbox-magnitude/alert-inbox")
    assert resp.status_code == 200
    group = resp.json()["items"][0]

    # Magnitude of the NEWEST item, so the card reports the firing it headlines.
    assert group["actual_count"] == 3
    assert group["expected_count"] == 8
    assert group["percent_delta"] == -42.5
    # ...while the worst deviation anywhere in the group survives for ordering.
    assert group["max_abs_percent_delta"] == 120.0
    # `scope_type` alone cannot label a group that mixes types.
    assert group["scope_type"] == "release_regression"
    assert group["scope_types"] == ["event", "release_regression"]
    # Rule id and rule name travel as ONE pair, sorted by name: the parallel
    # arrays sorted by different keys could not be zipped, so the card linked a
    # name to whichever monitor happened to sort first.
    assert group["rules"] == [
        {"id": str(rule_ids[1]), "name": "Release rule"},
        {"id": str(rule_ids[0]), "name": "Volume rule"},
    ]
    assert group["rule_names"] == ["Release rule", "Volume rule"]
    assert "rule_ids" not in group
    # How long this has been going, not just when it last spoke.
    assert _drop_tz(datetime.fromisoformat(group["first_delivery_at"])) == _drop_tz(first_at)
    assert _drop_tz(datetime.fromisoformat(group["latest_delivery_at"])) > _drop_tz(first_at)
    # Nobody has acted, so there is no name to show.
    assert group["acted_by_name"] is None


@pytest.mark.asyncio
async def test_lapsed_mute_stops_reporting_muted_until(client: AsyncClient) -> None:
    """A mute that has expired reported status `open` AND `muted_until` in the
    past, so the card rendered two contradictory claims."""
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Lapsed Mute", "slug": "lapsed-mute", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    group_id = uuid.uuid4()
    now = datetime.now(UTC)
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=now - timedelta(hours=2),
        items=[
            _inbox_item(
                scope_type="event",
                bucket=now - timedelta(hours=2),
                percent_delta=90.0,
                correlation_group_id=group_id,
            )
        ],
    )

    # Mute already lifted.
    async with TestSessionLocal() as session:
        session.add(
            AlertCorrelationState(
                project_id=project_id,
                correlation_group_id=group_id,
                status="muted",
                muted_until=now - timedelta(days=1),
            )
        )
        await session.commit()

    resp = await client.get("/api/v1/projects/lapsed-mute/alert-inbox")
    assert resp.status_code == 200
    group = resp.json()["items"][0]
    assert group["status"] == "open"
    assert group["muted_until"] is None

    # A mute still in force keeps reporting when it lifts.
    async with TestSessionLocal() as session:
        state = await session.scalar(
            select(AlertCorrelationState).where(
                AlertCorrelationState.correlation_group_id == group_id
            )
        )
        assert state is not None
        state.muted_until = now + timedelta(days=1)
        await session.commit()

    resp = await client.get("/api/v1/projects/lapsed-mute/alert-inbox")
    group = resp.json()["items"][0]
    assert group["status"] == "muted"
    assert group["muted_until"] is not None


@pytest.mark.asyncio
async def test_handled_group_never_outranks_an_untouched_open_one(client: AsyncClient) -> None:
    """Open work sorts above handled work, full stop.

    Ranking on "newest of last-spoke and last-acted-on" stamped `acted_at` for
    acknowledge, resolve, mute, reopen and false_positive alike, so the last N
    incidents a human TRIAGED took the top N ranks and pushed every untouched one
    off page one — a worse failure than the sinking it was meant to fix, and it
    did not fix that either (a mute freezes the key just the same, minutes later).
    """
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Handled Sort", "slug": "handled-sort", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    now = datetime.now(UTC)
    handled_group = uuid.uuid4()
    fresh_group = uuid.uuid4()

    async def seed(group_id: uuid.UUID, created_at: datetime) -> None:
        await _seed_inbox_delivery(
            project_id,
            scan_config_id=scan_config_id,
            destination_id=destination_id,
            rule_id=rule_ids[0],
            created_at=created_at,
            items=[
                _inbox_item(
                    scope_type="event",
                    bucket=created_at,
                    percent_delta=100.0,
                    correlation_group_id=group_id,
                )
            ],
        )

    # The one a human will handle is the NEWER of the two, so activity alone
    # would put it on top after the action.
    await seed(fresh_group, now - timedelta(days=5))
    await seed(handled_group, now - timedelta(minutes=5))

    # Before anyone acts, the newest delivery leads.
    resp = await client.get("/api/v1/projects/handled-sort/alert-inbox")
    assert [item["correlation_group_id"] for item in resp.json()["items"]] == [
        str(handled_group),
        str(fresh_group),
    ]

    resolve_resp = await client.post(
        f"/api/v1/projects/handled-sort/alert-inbox/{handled_group}/actions",
        json={"action": "resolve"},
    )
    assert resolve_resp.status_code == 200

    # (a) A resolved group must NOT outrank an untouched open one, however much
    # more recently it spoke or was acted on.
    resp = await client.get("/api/v1/projects/handled-sort/alert-inbox")
    assert [item["correlation_group_id"] for item in resp.json()["items"]] == [
        str(fresh_group),
        str(handled_group),
    ]


@pytest.mark.asyncio
async def test_muted_group_stays_findable_behind_the_status_filter(client: AsyncClient) -> None:
    """Reaching a muted incident is the status filter's job, not the sort's.

    A muted group is suppressed, so it records no further deliveries and its
    activity key is frozen: no ordering rule can keep it on page one while open
    incidents keep firing. Sinking it is therefore expected — what must NOT
    happen is it becoming unreachable.
    """
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Muted Reach", "slug": "muted-reach", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    now = datetime.now(UTC)
    muted_group = uuid.uuid4()

    async def seed(group_id: uuid.UUID, created_at: datetime) -> None:
        await _seed_inbox_delivery(
            project_id,
            scan_config_id=scan_config_id,
            destination_id=destination_id,
            rule_id=rule_ids[0],
            created_at=created_at,
            items=[
                _inbox_item(
                    scope_type="event",
                    bucket=created_at,
                    percent_delta=100.0,
                    correlation_group_id=group_id,
                )
            ],
        )

    await seed(muted_group, now - timedelta(hours=6))
    mute_resp = await client.post(
        f"/api/v1/projects/muted-reach/alert-inbox/{muted_group}/actions",
        json={"action": "mute", "muted_until": (now + timedelta(days=7)).isoformat()},
    )
    assert mute_resp.status_code == 200
    # The mute is IN FORCE, so both readings of "is it muted?" agree.
    assert mute_resp.json()["group"]["status"] == "muted"
    assert mute_resp.json()["group"]["muted"] is True
    assert mute_resp.json()["group"]["muted_until"] is not None

    # Five newer incidents across distinct groups bury it in the default view.
    for index in range(5):
        await seed(uuid.uuid4(), now - timedelta(minutes=index + 1))

    default_view = await client.get("/api/v1/projects/muted-reach/alert-inbox")
    listed = [item["correlation_group_id"] for item in default_view.json()["items"]]
    assert listed[-1] == str(muted_group)

    # (b) ...and the status filter still hands it straight back.
    filtered = await client.get(
        "/api/v1/projects/muted-reach/alert-inbox", params={"status": "muted"}
    )
    assert filtered.status_code == 200
    assert [item["correlation_group_id"] for item in filtered.json()["items"]] == [str(muted_group)]


@pytest.mark.asyncio
async def test_false_positive_reports_how_many_scopes_it_tightened(client: AsyncClient) -> None:
    """`release_regression` is not in RATCHETABLE_SCOPE_TYPES, so the button
    wrote nothing on 10 of 57 production groups while promising a permanent
    detection change. The count says which happened."""
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Override Count", "slug": "override-count", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    now = datetime.now(UTC)
    regression_group = uuid.uuid4()
    event_group = uuid.uuid4()
    for group_id, scope_type in ((regression_group, "release_regression"), (event_group, "event")):
        await _seed_inbox_delivery(
            project_id,
            scan_config_id=scan_config_id,
            destination_id=destination_id,
            rule_id=rule_ids[0],
            created_at=now - timedelta(hours=1),
            items=[
                _inbox_item(
                    scope_type=scope_type,
                    bucket=now - timedelta(hours=1),
                    percent_delta=100.0,
                    correlation_group_id=group_id,
                )
            ],
        )

    regression_resp = await client.post(
        f"/api/v1/projects/override-count/alert-inbox/{regression_group}/actions",
        json={"action": "false_positive"},
    )
    assert regression_resp.status_code == 200
    # The incident is still dismissed — only the ratchet is a no-op.
    assert regression_resp.json()["group"]["status"] == "false_positive"
    assert regression_resp.json()["overrides_written"] == 0

    event_resp = await client.post(
        f"/api/v1/projects/override-count/alert-inbox/{event_group}/actions",
        json={"action": "false_positive"},
    )
    assert event_resp.status_code == 200
    assert event_resp.json()["overrides_written"] == 1

    async with TestSessionLocal() as session:
        overrides = list(
            (
                await session.execute(
                    select(AnomalyScopeOverride).where(
                        AnomalyScopeOverride.project_id == project_id
                    )
                )
            ).scalars()
        )
        assert [override.scope_type for override in overrides] == ["event"]


@pytest.mark.asyncio
async def test_note_action_records_the_note_and_nothing_else(client: AsyncClient) -> None:
    """Documenting an incident used to require taking an action, and the stamp at
    the end of apply_alert_inbox_action was unconditional — so a note-only save
    forged the "already handled by X" line the card derives from acted_at
    ."""
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Note Only", "slug": "note-only", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    group_id = uuid.uuid4()
    now = datetime.now(UTC)
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=now - timedelta(hours=1),
        items=[
            _inbox_item(
                scope_type="event",
                bucket=now - timedelta(hours=1),
                percent_delta=100.0,
                correlation_group_id=group_id,
            )
        ],
    )

    # A note on a never-touched incident leaves it open and unstamped.
    note_resp = await client.post(
        f"/api/v1/projects/note-only/alert-inbox/{group_id}/actions",
        json={"action": "note", "note": "Watching the rollout"},
    )
    assert note_resp.status_code == 200
    group = note_resp.json()["group"]
    assert group["status"] == "open"
    assert group["note"] == "Watching the rollout"
    assert group["acted_at"] is None
    assert group["acted_by"] is None
    assert group["acted_by_name"] is None
    # `None`, not 0: a note cannot tighten anything, and reporting 0 let the UI
    # render "no scopes tightened" — a detection verdict — after an action that
    # never went near detection.
    assert note_resp.json()["overrides_written"] is None

    # A real decision stamps it, and names the human who took it.
    ack_resp = await client.post(
        f"/api/v1/projects/note-only/alert-inbox/{group_id}/actions",
        json={"action": "acknowledge"},
    )
    assert ack_resp.status_code == 200
    assert ack_resp.json()["group"]["acted_by_name"] == "Test User"
    acted_at = ack_resp.json()["group"]["acted_at"]
    assert acted_at is not None

    # A later note replaces the text without re-stamping the decision.
    second_note = await client.post(
        f"/api/v1/projects/note-only/alert-inbox/{group_id}/actions",
        json={"action": "note", "note": "Still watching"},
    )
    assert second_note.status_code == 200
    assert second_note.json()["group"]["status"] == "acknowledged"
    assert second_note.json()["group"]["note"] == "Still watching"
    assert _drop_tz(datetime.fromisoformat(second_note.json()["group"]["acted_at"])) == _drop_tz(
        datetime.fromisoformat(acted_at)
    )


@pytest.mark.asyncio
async def test_inbox_group_route_resolves_a_group_outside_the_lookback_window(
    client: AsyncClient,
) -> None:
    """An alert message deep-links its incident and the reader opens it late, so
    this route must ignore INBOX_LOOKBACK_DAYS — the links that most need to land
    are the old ones."""
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Deep Link", "slug": "deep-link", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    group_id = uuid.uuid4()
    now = datetime.now(UTC)
    aged_at = now - timedelta(days=60)
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=aged_at,
        items=[
            _inbox_item(
                scope_type="event",
                bucket=aged_at,
                percent_delta=100.0,
                correlation_group_id=group_id,
            )
        ],
    )

    # The list window has long since dropped it.
    listed = await client.get("/api/v1/projects/deep-link/alert-inbox")
    assert listed.status_code == 200
    assert listed.json()["total"] == 0

    resolved = await client.get(f"/api/v1/projects/deep-link/alert-inbox/{group_id}")
    assert resolved.status_code == 200
    group = resolved.json()
    assert group["correlation_group_id"] == str(group_id)
    assert group["status"] == "open"
    assert group["item_count"] == 1
    assert group["percent_delta"] == 100.0

    unknown = await client.get(f"/api/v1/projects/deep-link/alert-inbox/{uuid.uuid4()}")
    assert unknown.status_code == 404


@pytest.mark.asyncio
async def test_inbox_action_succeeds_on_a_group_outside_the_lookback_window(
    client: AsyncClient,
) -> None:
    """The action committed and THEN rebuilt the whole inbox to find the group it
    had just written, so an aged incident 404'd after a successful write and the
    UI reported an error for a change that landed."""
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Aged Action", "slug": "aged-action", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    group_id = uuid.uuid4()
    aged_at = datetime.now(UTC) - timedelta(days=45)
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=aged_at,
        items=[
            _inbox_item(
                scope_type="event",
                bucket=aged_at,
                percent_delta=100.0,
                correlation_group_id=group_id,
            )
        ],
    )

    resp = await client.post(
        f"/api/v1/projects/aged-action/alert-inbox/{group_id}/actions",
        json={"action": "resolve", "note": "Fixed in the next release"},
    )
    assert resp.status_code == 200
    assert resp.json()["group"]["status"] == "resolved"
    assert resp.json()["group"]["note"] == "Fixed in the next release"
    # An acknowledge/resolve cannot tighten a scope, so it reports "not
    # applicable" rather than a count of zero.
    assert resp.json()["overrides_written"] is None


@pytest.mark.asyncio
async def test_an_indefinite_mute_stays_reachable_after_its_deliveries_age_out(
    client: AsyncClient,
) -> None:
    """Muting is the act of stopping deliveries, and the list only sees
    deliveries — so 30 days later the incident dropped out of every filter while
    its suppression went on being enforced forever, taking the only Unmute
    control with it."""
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Silenced Window", "slug": "silenced-window", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    group_id = uuid.uuid4()
    aged_at = datetime.now(UTC) - timedelta(days=45)
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=aged_at,
        items=[
            _inbox_item(
                scope_type="event",
                bucket=aged_at,
                percent_delta=100.0,
                correlation_group_id=group_id,
            )
        ],
    )

    # `muted_until: null` IS the indefinite mute, and it is the one status
    # nothing ever releases: `_release_incident_decisions` skips it on purpose
    # and `_suppressed_correlation_group_ids` has no time bound.
    mute = await client.post(
        f"/api/v1/projects/silenced-window/alert-inbox/{group_id}/actions",
        json={"action": "mute", "muted_until": None},
    )
    assert mute.status_code == 200
    assert mute.json()["group"]["muted"] is True

    listing = await client.get("/api/v1/projects/silenced-window/alert-inbox")
    assert listing.status_code == 200
    assert [item["correlation_group_id"] for item in listing.json()["items"]] == [str(group_id)]

    # The filter the docs name as the only route back to Unmute. Before the fix
    # this was empty, because the status filter runs over groups already built
    # from windowed rows — it can subtract, never add.
    muted_only = await client.get(
        "/api/v1/projects/silenced-window/alert-inbox", params={"status": "muted"}
    )
    assert muted_only.status_code == 200
    assert [item["correlation_group_id"] for item in muted_only.json()["items"]] == [str(group_id)]
    assert muted_only.json()["total"] == 1

    # …and once the decision is lifted the incident is an aged incident like any
    # other again, i.e. OUT of the list. The rescue is gated on the suppression
    # still being in force, not on a state row merely existing.
    reopen = await client.post(
        f"/api/v1/projects/silenced-window/alert-inbox/{group_id}/actions",
        json={"action": "reopen"},
    )
    assert reopen.status_code == 200
    after = await client.get("/api/v1/projects/silenced-window/alert-inbox")
    assert after.json()["items"] == []
    assert after.json()["total"] == 0


@pytest.mark.asyncio
async def test_a_lapsed_mute_on_an_aged_incident_is_not_rescued(
    client: AsyncClient,
) -> None:
    """The rescue reads `_effective_inbox_status`, not `state.status`.

    A mute whose expiry has passed is OPEN again — the whole of that bug —
    and an open incident that stopped delivering is exactly the resolved-by-time
    case the 30-day window exists to forget. Keying the rescue on the stored
    string instead would turn the inbox into an unbounded archive of everything
    that ever fired and was once muted.
    """
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Lapsed Window", "slug": "lapsed-window", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    group_id = uuid.uuid4()
    aged_at = datetime.now(UTC) - timedelta(days=45)
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=aged_at,
        items=[
            _inbox_item(
                scope_type="event",
                bucket=aged_at,
                percent_delta=100.0,
                correlation_group_id=group_id,
            )
        ],
    )
    # The state, not the request, is this test's subject: what it needs is a
    # row carrying `muted` with an expiry that has passed. It used to POST the
    # lapsed instant directly, which the route now refuses with a 422 — a mute
    # whose end has already gone by is a silence no reader can honour, so it is
    # rejected at the door (the refusal itself is pinned in
    # test_alerting_service_regressions.py). So the mute is made the way an operator makes
    # one, with a real future expiry, and then TIME is what passes — written
    # onto the row directly, the same way ``test_lapsed_mute_stops_reporting_
    # muted_until`` above ages its own state. Nothing sweeps an expired mute,
    # which is exactly the point: the lapse only ever exists as a stored
    # instant that a reader compares against now.
    mute = await client.post(
        f"/api/v1/projects/lapsed-window/alert-inbox/{group_id}/actions",
        json={
            "action": "mute",
            "muted_until": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        },
    )
    assert mute.status_code == 200

    async with TestSessionLocal() as session:
        state = await session.scalar(
            select(AlertCorrelationState).where(
                AlertCorrelationState.correlation_group_id == group_id
            )
        )
        assert state is not None
        assert state.status == "muted"
        state.muted_until = datetime.now(UTC) - timedelta(days=1)
        await session.commit()

    listing = await client.get("/api/v1/projects/lapsed-window/alert-inbox")
    assert listing.json()["items"] == []
    assert listing.json()["total"] == 0


@pytest.mark.asyncio
async def test_inbox_says_where_its_window_really_starts_when_the_cap_shortens_it(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page claims "last 30 days"; the cap can make that untrue in silence.

    ``INBOX_MAX_SOURCE_ITEMS`` is applied to DELIVERY-ordered item rows before
    grouping, so a project loud enough to exceed it gets a window shorter than
    the documented one, with the oldest incidents simply absent — and absent
    looks exactly like handled. The response now names the instant the visible
    window really starts, and names nothing when the documented window held.

    Both branches are pinned, because "exactly at the cap" and "cut short by the
    cap" are the two the limit+1 probe exists to tell apart: fetching only the
    cap makes them identical and the honest case would report truncation too.
    """
    from tripl.services import _alerting_deliveries

    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Capped Window", "slug": "capped-window", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    now = datetime.now(UTC)
    # Three incidents, each one item, each a day apart and all well inside the
    # 30-day window: the only bound that can drop one here is the cap.
    sent_at = [now - timedelta(days=days) for days in (1, 2, 3)]
    group_ids = [uuid.uuid4() for _ in sent_at]
    for created_at, group_id in zip(sent_at, group_ids, strict=True):
        await _seed_inbox_delivery(
            project_id,
            scan_config_id=scan_config_id,
            destination_id=destination_id,
            rule_id=rule_ids[0],
            created_at=created_at,
            items=[
                _inbox_item(
                    scope_type="event",
                    bucket=created_at,
                    percent_delta=100.0,
                    correlation_group_id=group_id,
                )
            ],
        )

    monkeypatch.setattr(_alerting_deliveries, "INBOX_MAX_SOURCE_ITEMS", 2)
    truncated = await client.get("/api/v1/projects/capped-window/alert-inbox")
    assert truncated.status_code == 200
    body = truncated.json()
    # The two newest survive; the third is gone with no other explanation.
    assert [item["correlation_group_id"] for item in body["items"]] == [
        str(group_ids[0]),
        str(group_ids[1]),
    ]
    assert body["total"] == 2
    # …and the start reported is the OLDEST ADMITTED row's, not the cutoff and
    # not the first rejected row's.
    assert body["window_truncated_at"] is not None
    assert datetime.fromisoformat(body["window_truncated_at"]) == sent_at[1]

    # Exactly at the cap is NOT truncation: nothing was dropped, so the page is
    # entitled to go on saying "last 30 days".
    monkeypatch.setattr(_alerting_deliveries, "INBOX_MAX_SOURCE_ITEMS", 3)
    exact = await client.get("/api/v1/projects/capped-window/alert-inbox")
    assert exact.status_code == 200
    assert exact.json()["total"] == 3
    assert exact.json()["window_truncated_at"] is None


@pytest.mark.asyncio
async def test_inbox_group_reports_no_baseline_as_null_not_zero(client: AsyncClient) -> None:
    """A scope firing from a ZERO baseline is the loudest class there is, and the
    stored 0.0 is a placeholder, not a measurement.

    Copied off the column, it rendered "0%" on the card and sorted as the
    SMALLEST deviation in the group, while the delivery the card expands to
    correctly reported null — one payload family answering the same question two
    ways.
    """
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "No Baseline", "slug": "no-baseline", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    now = datetime.now(UTC)
    barren_group = uuid.uuid4()
    mixed_group = uuid.uuid4()

    # Nothing in this group ever had a baseline.
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=now - timedelta(hours=1),
        items=[
            _inbox_item(
                scope_type="event",
                bucket=now - timedelta(hours=1),
                percent_delta=0.0,
                actual_count=37,
                expected_count=0,
                correlation_group_id=barren_group,
            )
        ],
    )
    # This one's NEWEST item has no baseline, but an older one did — so the
    # headline number is null while the group still has a worst measured
    # deviation to be ordered by.
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=now - timedelta(hours=4),
        items=[
            _inbox_item(
                scope_type="event",
                bucket=now - timedelta(hours=4),
                percent_delta=-64.0,
                actual_count=9,
                expected_count=25,
                correlation_group_id=mixed_group,
            )
        ],
    )
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=now - timedelta(hours=2),
        items=[
            _inbox_item(
                scope_type="event",
                bucket=now - timedelta(hours=2),
                percent_delta=0.0,
                actual_count=12,
                expected_count=0,
                correlation_group_id=mixed_group,
            )
        ],
    )

    resp = await client.get("/api/v1/projects/no-baseline/alert-inbox")
    assert resp.status_code == 200
    groups = {group["correlation_group_id"]: group for group in resp.json()["items"]}

    barren = groups[str(barren_group)]
    assert barren["expected_count"] == 0
    assert barren["percent_delta"] is None
    # No row in the group has a baseline, so there is no measured deviation to be
    # the largest — emphatically not 0.0, which sorted it last.
    assert barren["max_abs_percent_delta"] is None

    mixed = groups[str(mixed_group)]
    assert mixed["percent_delta"] is None
    assert mixed["max_abs_percent_delta"] == 64.0

    # The deep link reads the same way.
    detail = await client.get(f"/api/v1/projects/no-baseline/alert-inbox/{barren_group}")
    assert detail.status_code == 200
    assert detail.json()["percent_delta"] is None
    assert detail.json()["max_abs_percent_delta"] is None


@pytest.mark.asyncio
async def test_inbox_action_returns_what_the_list_returned(client: AsyncClient) -> None:
    """Acknowledge must not redraw the card with different numbers.

    The action rebuilt the group from ALL of its rows while the list built it
    from rows inside INBOX_LOOKBACK_DAYS, so an incident with deliveries on both
    sides of the cutoff re-rendered with a different item_count, delivery_count,
    first_delivery_at, latest_bucket, max_abs_percent_delta, scope_names, rules
    and scan_names — with no state change that explained any of it.
    """
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Straddle", "slug": "straddle", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    now = datetime.now(UTC)
    group_id = uuid.uuid4()

    # Outside the window: bigger, older, and with its own scope name.
    outside_at = now - timedelta(days=45)
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=outside_at,
        items=[
            _inbox_item(
                scope_type="event",
                bucket=outside_at,
                percent_delta=900.0,
                correlation_group_id=group_id,
            )
        ],
    )
    # Inside the window.
    inside_at = now - timedelta(hours=3)
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=inside_at,
        items=[
            _inbox_item(
                scope_type="event",
                bucket=inside_at,
                percent_delta=110.0,
                correlation_group_id=group_id,
            )
        ],
    )

    listed = await client.get("/api/v1/projects/straddle/alert-inbox")
    assert listed.status_code == 200
    before = listed.json()["items"][0]
    assert before["item_count"] == 1
    assert before["max_abs_percent_delta"] == 110.0

    acted = await client.post(
        f"/api/v1/projects/straddle/alert-inbox/{group_id}/actions",
        json={"action": "acknowledge"},
    )
    assert acted.status_code == 200
    after = acted.json()["group"]

    # Everything the window decides is unchanged by the click.
    windowed_fields = (
        "item_count",
        "delivery_count",
        "first_delivery_at",
        "latest_bucket",
        "latest_delivery_at",
        "percent_delta",
        "max_abs_percent_delta",
        "scope_names",
        "scope_types",
        "rules",
        "rule_names",
        "scan_names",
    )
    assert {field: after[field] for field in windowed_fields} == {
        field: before[field] for field in windowed_fields
    }
    # ...and the list agrees with itself afterwards.
    relisted = (await client.get("/api/v1/projects/straddle/alert-inbox")).json()["items"][0]
    assert {field: relisted[field] for field in windowed_fields} == {
        field: before[field] for field in windowed_fields
    }
    # Only what the action actually decided moved.
    assert before["status"] == "open"
    assert after["status"] == "acknowledged"

    # The deep link is the one reading that DOES see the whole history — that is
    # its purpose, and it is why the action's window had to be explicit.
    deep = await client.get(f"/api/v1/projects/straddle/alert-inbox/{group_id}")
    assert deep.status_code == 200
    assert deep.json()["item_count"] == 2
    assert deep.json()["max_abs_percent_delta"] == 900.0


@pytest.mark.asyncio
async def test_inbox_never_reports_an_operators_email(client: AsyncClient) -> None:
    """`acted_by_name` used to fall back to the acting operator's EMAIL.

    Every project member can read the inbox, and this endpoint previously exposed
    only an opaque UUID, so the fallback turned incident cards into a roster of
    colleagues' addresses. An unnamed operator gets no name.
    """
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Nameless", "slug": "nameless", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    group_id = uuid.uuid4()
    now = datetime.now(UTC)
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=now - timedelta(hours=1),
        items=[
            _inbox_item(
                scope_type="event",
                bucket=now - timedelta(hours=1),
                percent_delta=100.0,
                correlation_group_id=group_id,
            )
        ],
    )

    # `name` is nullable on User, which is the only way acted_by fails to
    # resolve: the column is an FK, so it cannot point at a row that is not there.
    async with TestSessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == "test@example.com"))
        assert user is not None
        user.name = None
        await session.commit()

    acted = await client.post(
        f"/api/v1/projects/nameless/alert-inbox/{group_id}/actions",
        json={"action": "acknowledge"},
    )
    assert acted.status_code == 200
    group = acted.json()["group"]
    # The decision is still attributed — by id, which is not a personal detail.
    assert group["acted_by"] is not None
    assert group["acted_by_name"] is None
    assert "test@example.com" not in acted.text


@pytest.mark.asyncio
async def test_inbox_group_of_another_project_is_not_reachable(client: AsyncClient) -> None:
    """A correlation group is only ever addressed under its own project's slug.

    Both single-group routes filter on ``AlertDelivery.project_id``, so asking
    for somebody else's incident is a 404 rather than a cross-project read.
    """
    owner_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Group Owner", "slug": "group-owner", "description": ""},
    )
    await client.post(
        "/api/v1/projects",
        json={"name": "Group Stranger", "slug": "group-stranger", "description": ""},
    )
    owner_id = uuid.UUID(owner_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(owner_id)
    group_id = uuid.uuid4()
    now = datetime.now(UTC)
    await _seed_inbox_delivery(
        owner_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=now - timedelta(hours=1),
        items=[
            _inbox_item(
                scope_type="event",
                bucket=now - timedelta(hours=1),
                percent_delta=100.0,
                correlation_group_id=group_id,
            )
        ],
    )

    assert (
        await client.get(f"/api/v1/projects/group-owner/alert-inbox/{group_id}")
    ).status_code == 200

    stranger_read = await client.get(f"/api/v1/projects/group-stranger/alert-inbox/{group_id}")
    assert stranger_read.status_code == 404
    stranger_write = await client.post(
        f"/api/v1/projects/group-stranger/alert-inbox/{group_id}/actions",
        json={"action": "resolve"},
    )
    assert stranger_write.status_code == 404
    # ...and the write really did not land under the other project either.
    async with TestSessionLocal() as session:
        assert (
            await session.scalar(
                select(AlertCorrelationState).where(
                    AlertCorrelationState.correlation_group_id == group_id
                )
            )
        ) is None


@pytest.mark.asyncio
async def test_note_action_without_a_note_is_rejected(client: AsyncClient) -> None:
    """`{"action": "note"}` with no note was a silent 200 no-op.

    The note write is conditional on ``note is not None``, so the request looked
    accepted, changed nothing, and still inserted a correlation-state row. It
    used to mirror a guard on mute/muted_until; that one is gone, because a null
    ``muted_until`` is now the indefinite mute rather than a missing field.
    This guard stands alone and is still needed.
    """
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Empty Note", "slug": "empty-note", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    group_id = uuid.uuid4()
    now = datetime.now(UTC)
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=now - timedelta(hours=1),
        items=[
            _inbox_item(
                scope_type="event",
                bucket=now - timedelta(hours=1),
                percent_delta=100.0,
                correlation_group_id=group_id,
            )
        ],
    )

    missing = await client.post(
        f"/api/v1/projects/empty-note/alert-inbox/{group_id}/actions",
        json={"action": "note"},
    )
    assert missing.status_code == 422
    # Nothing was written on the way to rejecting it.
    async with TestSessionLocal() as session:
        assert (
            await session.scalar(
                select(AlertCorrelationState).where(
                    AlertCorrelationState.correlation_group_id == group_id
                )
            )
        ) is None

    # An EMPTY note is still valid — it is the documented way to clear one.
    await client.post(
        f"/api/v1/projects/empty-note/alert-inbox/{group_id}/actions",
        json={"action": "note", "note": "Was investigating"},
    )
    cleared = await client.post(
        f"/api/v1/projects/empty-note/alert-inbox/{group_id}/actions",
        json={"action": "note", "note": ""},
    )
    assert cleared.status_code == 200
    assert cleared.json()["group"]["note"] is None


async def _seed_inbox_group(client: AsyncClient, slug: str, name: str) -> uuid.UUID:
    """One project, one seeded delivery, one correlation group to act on.

    The indefinite-mute tests below both need exactly this and nothing else, and
    the eight-line seed is the bulk of either one.
    """
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": name, "slug": slug, "description": ""},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    group_id = uuid.uuid4()
    now = datetime.now(UTC)
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=now - timedelta(hours=1),
        items=[
            _inbox_item(
                scope_type="event",
                bucket=now - timedelta(hours=1),
                percent_delta=100.0,
                correlation_group_id=group_id,
            )
        ],
    )
    return group_id


@pytest.mark.asyncio
async def test_inbox_mute_without_an_expiry_is_an_indefinite_mute(client: AsyncClient) -> None:
    """`{"action": "mute"}` with no expiry means "muted until I unmute".

    The validator used to reject it with a 422, so an operator watching a scope
    they already KNEW was broken had to invent an end date, and got paged again
    the moment they guessed too short. A null ``muted_until`` on a
    muted row is the encoding, and it has to survive the whole round trip: the
    column stays NULL, the group still reads ``muted``, and the card gets
    ``muted: true`` with ``muted_until: null`` — which is the pair the frontend
    renders as "muted indefinitely" instead of "muted until <date>".
    """
    group_id = await _seed_inbox_group(client, "mute-forever", "Mute Forever")

    mute_resp = await client.post(
        f"/api/v1/projects/mute-forever/alert-inbox/{group_id}/actions",
        json={"action": "mute"},
    )
    assert mute_resp.status_code == 200
    group = mute_resp.json()["group"]
    assert group["status"] == "muted"
    assert group["muted"] is True
    # NOT coerced into some default expiry on the way in.
    assert group["muted_until"] is None

    # The stored row carries the same NULL, so nothing downstream can mistake it
    # for a mute that ran out.
    async with TestSessionLocal() as session:
        state = await session.scalar(
            select(AlertCorrelationState).where(
                AlertCorrelationState.correlation_group_id == group_id
            )
        )
        assert state is not None
        assert state.status == "muted"
        assert state.muted_until is None

    # An indefinitely muted group sinks in the default view forever — it records
    # no further deliveries — so `?status=muted` is the ONLY practical way back
    # to it, and it must not read as "open" to the filter.
    filtered = await client.get(
        "/api/v1/projects/mute-forever/alert-inbox", params={"status": "muted"}
    )
    assert filtered.status_code == 200
    assert [item["correlation_group_id"] for item in filtered.json()["items"]] == [str(group_id)]

    detail = await client.get(f"/api/v1/projects/mute-forever/alert-inbox/{group_id}")
    assert detail.status_code == 200
    assert detail.json()["status"] == "muted"
    assert detail.json()["muted"] is True
    assert detail.json()["muted_until"] is None


@pytest.mark.asyncio
async def test_reopen_lifts_an_indefinite_inbox_mute(client: AsyncClient) -> None:
    """Reopen is the ONLY exit from a mute with no expiry — nothing else can end it.

    A timed mute is released by the passage of time in
    ``_suppressed_correlation_group_ids``; an indefinite one is released by a
    human and by nobody else, so if ``reopen`` ever stopped nulling the column or
    stopped resetting the status, the operator would hold an unbreakable mute
    with no way out through the API. That is a worse failure than the one
    an earlier fix addressed, and it is what this test stands guard over.
    """
    group_id = await _seed_inbox_group(client, "unmute-forever", "Unmute Forever")

    mute_resp = await client.post(
        f"/api/v1/projects/unmute-forever/alert-inbox/{group_id}/actions",
        json={"action": "mute"},
    )
    assert mute_resp.status_code == 200
    assert mute_resp.json()["group"]["muted"] is True

    reopen_resp = await client.post(
        f"/api/v1/projects/unmute-forever/alert-inbox/{group_id}/actions",
        json={"action": "reopen"},
    )
    assert reopen_resp.status_code == 200
    group = reopen_resp.json()["group"]
    assert group["status"] == "open"
    assert group["muted"] is False
    assert group["muted_until"] is None

    async with TestSessionLocal() as session:
        state = await session.scalar(
            select(AlertCorrelationState).where(
                AlertCorrelationState.correlation_group_id == group_id
            )
        )
        assert state is not None
        assert state.status == "open"
        assert state.muted_until is None


@pytest.mark.asyncio
async def test_open_incident_count_agrees_with_the_inbox_it_badges(client: AsyncClient) -> None:
    """The sidebar badged `alert_destination_count`, so it read "Alerting 1" while
    52 incidents sat open. A badge that disagrees with the page it
    labels is worse than none, so it is asserted equal to the page's own total."""
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Open Badge", "slug": "open-badge", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    now = datetime.now(UTC)

    async def seed_group(created_at: datetime) -> uuid.UUID:
        group_id = uuid.uuid4()
        await _seed_inbox_delivery(
            project_id,
            scan_config_id=scan_config_id,
            destination_id=destination_id,
            rule_id=rule_ids[0],
            created_at=created_at,
            items=[
                _inbox_item(
                    scope_type="event",
                    bucket=created_at,
                    percent_delta=80.0,
                    correlation_group_id=group_id,
                )
            ],
        )
        return group_id

    untouched = await seed_group(now - timedelta(hours=1))
    resolved = await seed_group(now - timedelta(hours=2))
    lapsed_mute = await seed_group(now - timedelta(hours=3))
    live_mute = await seed_group(now - timedelta(hours=4))
    # Older than INBOX_LOOKBACK_DAYS: the page cannot see it, so neither may the
    # badge, however open it looks.
    await seed_group(now - timedelta(days=40))

    async with TestSessionLocal() as session:
        session.add_all(
            [
                AlertCorrelationState(
                    project_id=project_id,
                    correlation_group_id=resolved,
                    status="resolved",
                ),
                AlertCorrelationState(
                    project_id=project_id,
                    correlation_group_id=lapsed_mute,
                    status="muted",
                    muted_until=now - timedelta(hours=1),
                ),
                AlertCorrelationState(
                    project_id=project_id,
                    correlation_group_id=live_mute,
                    status="muted",
                    muted_until=now + timedelta(days=2),
                ),
            ]
        )
        await session.commit()

    inbox = (
        await client.get("/api/v1/projects/open-badge/alert-inbox", params={"status": "open"})
    ).json()
    summary = (await client.get("/api/v1/projects/open-badge")).json()["summary"]

    # `untouched` plus `lapsed_mute` — a mute that has run out is open again.
    assert inbox["total"] == 2
    assert {group["correlation_group_id"] for group in inbox["items"]} == {
        str(untouched),
        str(lapsed_mute),
    }
    assert summary["open_incident_count"] == inbox["total"]
    # ...and it is emphatically not the old destination count.
    assert summary["alert_destination_count"] == 1


@pytest.mark.asyncio
async def test_manual_reopen_is_recorded_and_other_statuses_carry_no_reopen(
    client: AsyncClient,
) -> None:
    """A person's Reopen leaves ``reopened_at`` / ``reopen_reason=manual``; an
    incident that is not open reports neither."""
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Reopen Record", "slug": "reopen-record", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    group_id = uuid.uuid4()
    now = datetime.now(UTC)
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=now - timedelta(hours=1),
        items=[
            _inbox_item(
                scope_type="event",
                bucket=now - timedelta(hours=1),
                percent_delta=100.0,
                correlation_group_id=group_id,
            )
        ],
    )
    url = f"/api/v1/projects/reopen-record/alert-inbox/{group_id}/actions"

    resolved = (await client.post(url, json={"action": "resolve"})).json()["group"]
    assert resolved["status"] == "resolved"
    assert resolved["reopened_at"] is None and resolved["reopen_reason"] is None

    reopened = (await client.post(url, json={"action": "reopen"})).json()["group"]
    assert reopened["status"] == "open"
    assert reopened["reopen_reason"] == "manual"
    assert reopened["reopened_at"] is not None

    acked = (await client.post(url, json={"action": "acknowledge"})).json()["group"]
    assert acked["reopened_at"] is None and acked["reopen_reason"] is None
