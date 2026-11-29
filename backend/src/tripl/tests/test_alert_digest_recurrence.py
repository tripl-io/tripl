"""Recurring incidents in a digest, and what the delivery keeps of its verdict.

The case behind these tests: a daily digest whose headline read "worst ... down
100%" over a single time range, so its lines read like one incident. Most of
them were one rarely used event. Only a handful of devices reach its screen
in an hour, and each sends hundreds of rows in a few seconds, so its hourly
count is either 0 or a burst of hundreds. Scored against a dense stream's
hour-of-week baseline, the bursts are spikes and the empty hours are drops.
Every one of those incidents had been delivered dozens of times since the
summer, while the stream around it never had a gap. Next to it sat a genuine,
first-time rise in a dense event.

The fixtures below rebuild that shape with neutral names: ``slider_moved`` is
the 0-or-burst event, ``screen_view`` the dense event of the same stream.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.alert_templates import (
    ALERT_FOOTER_TEXT,
    ALERT_MESSAGE_FORMAT_PLAIN,
    ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
    DIGEST_ALERT_ITEMS_TEMPLATES,
    DIGEST_DRIFT_ALERT_ITEMS_TEMPLATES,
)
from tripl.alert_timeline import is_recurring, recurrence_text
from tripl.models import Base
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.alert_pending_item import AlertPendingItem
from tripl.models.alert_rule import AlertRule
from tripl.models.data_source import DataSource
from tripl.models.event_metric import EventMetric
from tripl.models.event_type import EventType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig
from tripl.worker.tasks import alert_flush
from tripl.worker.tasks import alerts_messages as am
from tripl.worker.tasks.alerts_ai_grounding import (
    RECURRING_GUIDANCE,
    STREAM_TOTALS_GUIDANCE,
    history_clause,
)
from tripl.worker.tasks.metrics import dispatch as metrics_dispatch

_ZONE = "Europe/Berlin"
_ALL_FORMATS = (
    ALERT_MESSAGE_FORMAT_PLAIN,
    ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
)

# ── the series ────────────────────────────────────────────────────────────

_SERIES_END = datetime(2026, 11, 27, 0, tzinfo=UTC)
_SERIES_WEEKS = 4


def _hours(weeks: int = _SERIES_WEEKS) -> list[datetime]:
    start = _SERIES_END - timedelta(weeks=weeks)
    return [start + timedelta(hours=offset) for offset in range(weeks * 7 * 24)]


def _sparse_count(at: datetime) -> int:
    """0 most hours, a burst of 85-1,300 rows from one or two devices in others.

    Deterministic, so a failure reproduces: a burst in roughly one hour in
    three, its size cycling through what one device dragging a slider sends.
    """
    index = int(at.timestamp() // 3600)
    if index % 3:
        return 0
    return (85, 436, 1_091, 167, 1_326, 230)[index % 6 // 3 + (index // 7) % 5]


def _dense_count(at: datetime) -> int:
    """A busy event: a few hundred rows an hour, a daily rhythm, never zero."""
    return 220 + 15 * ((at.hour + 6) % 24)


def test_the_fixture_series_have_the_real_shape() -> None:
    """Guard the fixture itself: mostly zeros with bursts, next to a dense one."""
    sparse = [_sparse_count(at) for at in _hours()]
    dense = [_dense_count(at) for at in _hours()]

    zero_share = sparse.count(0) / len(sparse)
    assert 0.6 < zero_share < 0.7
    assert max(sparse) >= 1_000
    assert min(value for value in sparse if value) >= 85
    assert min(dense) > 200
    assert len(sparse) == _SERIES_WEEKS * 7 * 24


# ── rendering ─────────────────────────────────────────────────────────────

_INCIDENT_URL = "https://tripl.example/o/acme/p/shop/alerting/d?incident={}"


def _item(
    name: str,
    direction: str,
    actual: float,
    expected: float,
    *,
    bucket: datetime,
    prior: int | None = None,
    first: datetime | None = None,
    scope_type: str = "event",
) -> AlertDeliveryItem:
    group = uuid.uuid4()
    return AlertDeliveryItem(
        id=uuid.uuid4(),
        delivery_id=uuid.uuid4(),
        scope_type=scope_type,
        scope_ref=f"ref-{name}",
        scope_name=name,
        bucket=bucket,
        direction=direction,
        actual_count=float(actual),
        expected_count=float(expected),
        absolute_delta=float(actual - expected),
        percent_delta=abs(actual - expected) / expected * 100 if expected else 0.0,
        details_path=_INCIDENT_URL.format(group.hex[:8]),
        monitoring_path=None,
        correlation_group_id=group,
        group_prior_deliveries=prior,
        group_first_delivered_at=first,
    )


_AUG_8 = datetime(2026, 8, 8, 7, tzinfo=UTC)
_SEP_2 = datetime(2026, 9, 2, 7, tzinfo=UTC)


def _morning() -> list[AlertDeliveryItem]:
    """One digest: the chronic 0-or-burst event in both directions, beside a
    first-time rise and a first-time partial drop in dense events."""
    return [
        _item(
            "slider_moved",
            "drop",
            0,
            520.8,
            bucket=datetime(2026, 11, 26, 12, tzinfo=UTC),
            prior=34,
            first=_AUG_8,
        ),
        _item(
            "slider_moved",
            "spike",
            581,
            110.4,
            bucket=datetime(2026, 11, 26, 14, tzinfo=UTC),
            prior=20,
            first=_SEP_2,
        ),
        _item(
            "screen_view",
            "spike",
            278,
            102.1,
            bucket=datetime(2026, 11, 26, 14, tzinfo=UTC),
            prior=0,
        ),
        _item(
            "checkout_open",
            "drop",
            60,
            100,
            bucket=datetime(2026, 11, 26, 9, tzinfo=UTC),
            prior=0,
        ),
    ]


def _fixtures(
    items: list[AlertDeliveryItem], message_format: str, items_template: str | None = None
) -> dict[str, Any]:
    destination = AlertDestination(
        id=uuid.uuid4(), project_id=uuid.uuid4(), type=AlertDestinationType.slack, name="#a"
    )
    rule = AlertRule(
        id=uuid.uuid4(),
        destination_id=destination.id,
        name="App",
        message_format=message_format,
        items_template=items_template,
    )
    delivery = AlertDelivery(
        id=uuid.uuid4(),
        project_id=destination.project_id,
        scan_config_id=uuid.uuid4(),
        destination_id=destination.id,
        rule_id=rule.id,
        channel=AlertDestinationType.slack,
        matched_count=len(items),
    )
    delivery.items = items
    project = Project(id=delivery.project_id, name="shop", slug="shop", description="")
    return {
        "delivery": delivery,
        "destination": destination,
        "rule": rule,
        "scan_name": "App events",
        "project": project,
    }


def _render(
    items: list[AlertDeliveryItem], message_format: str, items_template: str | None = None
) -> str:
    text, _fmt = am._render_delivery_message(
        **_fixtures(items, message_format, items_template),
        digest=True,
        project_timezone=_ZONE,
    )
    return text


def test_the_digest_marks_recurring_lines_and_lists_them_after_new_ones() -> None:
    items = _morning()
    text = _render(items, ALERT_MESSAGE_FORMAT_PLAIN)

    def url(item: AlertDeliveryItem) -> str:
        return f"\n  details: {item.details_path}"

    slider_drop, slider_spike, view_spike, checkout_drop = items
    assert text.splitlines() == [
        # A first-time drop is named, not the chronic 100% one.
        "[tripl · shop] 4 alerts · 2 down, 2 up · worst checkout_open down 40%",
        "Nov 26, 10:00–15:00 Europe/Berlin",
        "2 down",
        *f"▼ 10:00 checkout_open 60 vs 100 (40.0%){url(checkout_drop)}".splitlines(),
        *(
            "▼ 13:00 slider_moved 0 vs 520.8 (100.0%) ↕ dropped at 13:00, spiked at 15:00"
            f" · recurring: 34 deliveries since Aug 8{url(slider_drop)}"
        ).splitlines(),
        "",
        "2 up",
        *f"▲ 15:00 screen_view 278 vs 102.1 (172.3%){url(view_spike)}".splitlines(),
        *(
            "▲ 15:00 slider_moved 581 vs 110.4 (426.3%) ↕ dropped at 13:00, spiked at 15:00"
            f" · recurring: 20 deliveries since Sep 2{url(slider_spike)}"
        ).splitlines(),
        # The default digest closes with what tripl is and what to do.
        "",
        ALERT_FOOTER_TEXT,
    ]


@pytest.mark.parametrize("message_format", _ALL_FORMATS)
def test_the_mark_is_on_every_format_and_only_on_recurring_lines(message_format: str) -> None:
    text = _render(_morning(), message_format)

    # The mark has no character any of the four formats reserves, so it reads
    # the same in each; the escaper still sees it (see the next test).
    assert text.count(" · recurring: ") == 2
    assert " · recurring: 34 deliveries since Aug 8" in text
    assert " · recurring: 20 deliveries since Sep 2" in text
    lines = [line for line in text.splitlines() if "screen" in line or "checkout" in line]
    assert lines and all("recurring" not in line for line in lines)


def test_a_first_delivery_in_another_year_names_the_year() -> None:
    """Without the year, "since Dec 30" in January reads as eleven months
    later than it was."""
    item = _item(
        "slider_moved",
        "drop",
        0,
        50,
        bucket=datetime(2026, 1, 3, 12, tzinfo=UTC),
        prior=1,
        first=datetime(2025, 12, 30, 9, tzinfo=UTC),
    )

    text = _render([item], ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2)

    assert " · recurring: 1 delivery since Dec 30 2025" in text


def test_a_recurring_markdownv2_digest_passes_the_strict_parser() -> None:
    """Telegram rejects the whole message over one unescaped character, so
    the recurring mark is checked by the same strict parser as the rest of
    the digest, with a scope name full of reserved characters beside it."""
    from tripl.tests.test_alert_digest_timeline import _assert_strict_markdownv2

    reserved = _item(
        "slider.moved_(v2)",
        "drop",
        0,
        50,
        bucket=datetime(2026, 1, 3, 12, tzinfo=UTC),
        prior=1,
        first=datetime(2025, 12, 30, 9, tzinfo=UTC),
    )
    for items in (_morning(), [*_morning(), reserved]):
        text = _render(items, ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2)
        assert " · recurring: " in text
        _assert_strict_markdownv2(text)


def test_a_saved_items_template_is_left_as_written() -> None:
    template = "- ${scope_name} ${actual_count}"
    text = _render(_morning(), ALERT_MESSAGE_FORMAT_PLAIN, items_template=template)

    assert "recurring" not in text
    assert "- slider_moved 0" in text


def test_a_custom_template_can_opt_into_the_mark() -> None:
    text = _render(
        _morning()[:1], ALERT_MESSAGE_FORMAT_PLAIN, items_template="${scope_name}${recurrence}"
    )

    assert "slider_moved · recurring: 34 deliveries since Aug 8" in text


def test_every_default_digest_template_includes_the_mark() -> None:
    for templates in (DIGEST_ALERT_ITEMS_TEMPLATES, DIGEST_DRIFT_ALERT_ITEMS_TEMPLATES):
        assert all("${recurrence}" in template for template in templates.values())


def test_the_headline_names_a_recurring_item_only_when_nothing_else_moved() -> None:
    chronic = _morning()[:2]

    assert am._digest_headline(chronic, 2).endswith("worst slider_moved down 100%")
    # And a first-time spike beats a recurring drop.
    with_rise = [*chronic, _morning()[2]]
    assert am._digest_headline(with_rise, 3).endswith("worst screen_view up 172%")


def test_recurring_scopes_keep_their_headline_counts() -> None:
    items = _morning()

    groups = am._digest_groups(items)

    assert [heading for heading, _ in groups] == ["2 down", "2 up"]
    assert [[item.scope_name for item in group] for _, group in groups] == [
        ["checkout_open", "slider_moved"],
        ["screen_view", "slider_moved"],
    ]


def test_rows_without_a_recorded_history_are_never_called_recurring() -> None:
    legacy = _item("old_row", "drop", 0, 50, bucket=datetime(2026, 11, 26, 9, tzinfo=UTC))

    assert legacy.group_prior_deliveries is None
    assert not is_recurring(legacy)
    assert recurrence_text(legacy, UTC) == ""
    assert history_clause(legacy, UTC) == ""


# ── the AI note ──────────────────────────────────────────────────────────


def _capture_prompt(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    captured: dict[str, str] = {}

    def fake_complete(system_prompt: str, user_prompt: str, **kwargs: object) -> str:
        captured["user_prompt"] = user_prompt
        return "explained"

    monkeypatch.setattr("tripl.services.llm_service.is_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr("tripl.services.llm_service.complete", fake_complete)
    return captured


def test_the_ai_prompt_carries_each_incident_s_history_and_the_guidance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _capture_prompt(monkeypatch)

    am._build_ai_explanation(
        _fixtures(_morning(), ALERT_MESSAGE_FORMAT_PLAIN)["delivery"],
        scan_name="App events",
        project_name="shop",
        item_context_cache={},
        project_timezone=_ZONE,
    )

    prompt = captured["user_prompt"]
    assert (
        "- [event] slider_moved: drop, actual 0.0 vs expected 520.8 (+100%), "
        "bucket 2026-11-26 13:00, incident history: delivered 34 times before, "
        "first on 2026-08-08"
    ) in prompt
    assert "screen_view: spike, actual 278.0 vs expected 102.1 (+172%), " in prompt
    assert "bucket 2026-11-26 15:00, incident history: first delivery" in prompt
    assert RECURRING_GUIDANCE in prompt


def test_a_window_with_no_recurring_item_gets_no_recurring_guidance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _capture_prompt(monkeypatch)

    am._build_ai_explanation(
        _fixtures(_morning()[2:], ALERT_MESSAGE_FORMAT_PLAIN)["delivery"],
        scan_name="s",
        project_name="p",
        item_context_cache={},
    )

    assert RECURRING_GUIDANCE not in captured["user_prompt"]


# ── the database: what a delivery snapshots, and the stream totals ────────


@pytest.fixture
def sync_session_factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'recurrence.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
        Base.metadata.drop_all(engine)
    finally:
        engine.dispose()


def _seed(
    session: Session, *, cron: str | None, last_flushed_at: datetime | None = None
) -> tuple[ScanConfig, AlertDestination, AlertRule, EventType]:
    project = Project(id=uuid.uuid4(), name="Shop", slug="shop", description="", timezone="UTC")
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
    config = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=data_source.id,
        project_id=project.id,
        name="App events",
        base_query="SELECT time, event_name FROM events",
        time_column="time",
        cardinality_threshold=100,
        interval="1h",
    )
    settings = ProjectAnomalySettings(
        project_id=project.id,
        anomaly_detection_enabled=True,
        sigma_threshold=3.0,
        min_expected_count=10,
    )
    event_type = EventType(
        id=uuid.uuid4(), project_id=project.id, name="app", display_name="App", description=""
    )
    destination = AlertDestination(
        id=uuid.uuid4(),
        project_id=project.id,
        type="slack",
        name="Main Slack",
        enabled=True,
        webhook_url_encrypted="secret",
        delivery_schedule_cron=cron,
        last_flushed_at=last_flushed_at,
    )
    rule = AlertRule(
        id=uuid.uuid4(),
        destination_id=destination.id,
        name="Everything",
        enabled=True,
        include_project_total=False,
        include_event_types=True,
        include_events=False,
        notify_on_spike=True,
        notify_on_drop=True,
        min_percent_delta=0,
        min_absolute_delta=0,
        min_expected_count=0,
        cooldown_minutes=1440,
    )
    session.add_all([project, data_source, config, settings, event_type, destination, rule])
    session.commit()
    return config, destination, rule, event_type


_RECENT = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)


def _fire(session: Session, config: ScanConfig, event_type: EventType) -> None:
    session.add(
        EventMetric(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            event_id=None,
            event_type_id=event_type.id,
            bucket=_RECENT,
            count=0,
        )
    )
    session.add(
        MetricAnomaly(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            event_type_id=event_type.id,
            event_id=None,
            scope_type="event_type",
            scope_ref=str(event_type.id),
            bucket=_RECENT,
            direction="drop",
            actual_count=0.0,
            expected_count=520.8,
            stddev=1.0,
            z_score=-10.0,
        )
    )
    session.commit()


def _history(
    session: Session,
    config: ScanConfig,
    destination: AlertDestination,
    rule: AlertRule,
    group_id: uuid.UUID,
    *,
    sent: int,
    failed: int,
    start: datetime,
) -> None:
    """``sent`` daily sent deliveries of the incident from ``start``, plus
    ``failed`` failed ones, which never reached a reader."""
    for index in range(sent + failed):
        at = start + timedelta(days=index)
        delivery = AlertDelivery(
            id=uuid.uuid4(),
            project_id=config.project_id,
            scan_config_id=config.id,
            destination_id=destination.id,
            rule_id=rule.id,
            status="sent" if index < sent else "failed",
            channel="slack",
            matched_count=1,
            created_at=at,
            sent_at=at if index < sent else None,
        )
        session.add(delivery)
        session.flush()
        session.add(
            AlertDeliveryItem(
                id=uuid.uuid4(),
                delivery_id=delivery.id,
                scope_type="event_type",
                scope_ref=str(uuid.uuid4()),
                scope_name="app",
                bucket=at,
                direction="drop",
                actual_count=0.0,
                expected_count=100.0,
                absolute_delta=100.0,
                percent_delta=100.0,
                correlation_group_id=group_id,
            )
        )
    session.commit()


def test_a_digest_item_keeps_its_detection_time_and_its_incident_history(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config, destination, rule, event_type = _seed(
            session, cron="* * * * *", last_flushed_at=datetime.now(UTC) - timedelta(hours=2)
        )
        _fire(session, config, event_type)
        metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        session.commit()
        pending = session.execute(select(AlertPendingItem)).scalars().one()
        scored_at = pending.updated_at
        _history(
            session,
            config,
            destination,
            rule,
            pending.correlation_group_id,
            sent=34,
            failed=2,
            start=_AUG_8,
        )

    from tripl.worker.tasks import alert_digest_send as digest_module
    from tripl.worker.tasks import alerts as alerts_module

    monkeypatch.setattr(alert_flush, "_get_sync_session", sync_session_factory)
    monkeypatch.setattr(alerts_module.send_alert_delivery, "delay", lambda _id: None)
    monkeypatch.setattr(digest_module.send_alert_digest, "delay", lambda _ids: None)
    alert_flush.flush_due_alert_digests.run()

    with sync_session_factory() as session:
        item = session.execute(
            select(AlertDeliveryItem).where(AlertDeliveryItem.group_prior_deliveries.is_not(None))
        ).scalar_one()
        assert item.group_prior_deliveries == 34
        assert item.group_first_delivered_at is not None
        assert item.group_first_delivered_at.replace(tzinfo=UTC) == _AUG_8
        # The scored-at moment of the buffered line, not the flush.
        assert item.detected_at is not None
        assert item.detected_at.replace(tzinfo=None) == scored_at.replace(tzinfo=None)
        assert recurrence_text(item, UTC) == "recurring: 34 deliveries since Aug 8"


def test_an_immediate_item_is_a_first_delivery_detected_now(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        config, _destination, _rule, event_type = _seed(session, cron=None)
        _fire(session, config, event_type)
        before = datetime.now(UTC)

        metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        session.commit()

        item = session.execute(select(AlertDeliveryItem)).scalars().one()
        assert item.group_prior_deliveries == 0
        assert item.group_first_delivered_at is None
        assert item.detected_at is not None
        assert item.detected_at.replace(tzinfo=UTC) >= before
        assert not is_recurring(item)


def _stream(
    session: Session, config: ScanConfig, event_type: EventType
) -> tuple[uuid.UUID, EventType]:
    """Four weeks of hourly counts: the 0-or-burst event in the ``app`` type,
    and a dense second type, so the project total is both.

    The event's own catalog row is not needed: the totals read only the
    stored counts, and SQLite does not enforce the foreign key."""
    sparse_id = uuid.uuid4()
    other = EventType(
        id=uuid.uuid4(),
        project_id=config.project_id,
        name="screen",
        display_name="Screen",
        description="",
    )
    session.add(other)
    session.flush()
    rows = []
    for at in _hours():
        rows.append(
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                event_id=sparse_id,
                # Event rows carry no type: the type's own row is keyed on it.
                event_type_id=None,
                bucket=at,
                count=_sparse_count(at),
            )
        )
        rows.append(
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                event_id=None,
                event_type_id=event_type.id,
                bucket=at,
                count=_sparse_count(at) + 3 * _dense_count(at),
            )
        )
        rows.append(
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                event_id=None,
                event_type_id=other.id,
                bucket=at,
                count=10 * _dense_count(at),
            )
        )
    session.add_all(rows)
    session.commit()
    return sparse_id, other


def test_the_ai_prompt_quotes_the_stream_totals_beside_a_week_earlier(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _capture_prompt(monkeypatch)
    with sync_session_factory() as session:
        config, _destination, _rule, event_type = _seed(session, cron=None)
        sparse, other = _stream(session, config, event_type)
        drop_at = datetime(2026, 11, 26, 13, tzinfo=UTC)  # a zero hour
        assert _sparse_count(drop_at) == 0
        event_item = _item("slider_moved", "drop", 0, 520.8, bucket=drop_at, prior=34, first=_AUG_8)
        event_item.scope_ref = str(sparse)
        event_item.event_type_id = event_type.id
        type_item = _item(
            "screen",
            "spike",
            10 * _dense_count(drop_at) * 2,
            10 * _dense_count(drop_at),
            bucket=drop_at,
            prior=0,
            scope_type="event_type",
        )
        type_item.scope_ref = str(other.id)
        delivery = _fixtures([event_item, type_item], ALERT_MESSAGE_FORMAT_PLAIN)["delivery"]
        delivery.scan_config_id = config.id
        delivery.project_id = config.project_id

        am._build_ai_explanation(
            delivery,
            scan_name="App events",
            project_name="Shop",
            item_context_cache={},
            session=session,
            project_timezone="UTC",
        )

    prompt = captured["user_prompt"]
    week_before = drop_at - timedelta(days=7)
    app_now = _sparse_count(drop_at) + 3 * _dense_count(drop_at)
    app_before = _sparse_count(week_before) + 3 * _dense_count(week_before)
    total_now = app_now + 10 * _dense_count(drop_at)
    total_before = app_before + 10 * _dense_count(week_before)
    assert "Stream totals at the alerted buckets" in prompt
    assert (
        f"- event type app at 2026-11-26 13:00: {app_now} (a week earlier: {app_before})"
    ) in prompt
    assert (
        f"- all event types at 2026-11-26 13:00: {total_now} (a week earlier: {total_before})"
    ) in prompt
    assert STREAM_TOTALS_GUIDANCE in prompt
    assert RECURRING_GUIDANCE in prompt
