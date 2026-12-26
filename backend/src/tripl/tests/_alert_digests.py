"""A digest rule with pending items, and one digest or flush pass over it."""

from __future__ import annotations

import html
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session, sessionmaker

from tripl.alert_templates import ALERT_MESSAGE_FORMAT_PLAIN, ALERT_MESSAGE_FORMAT_SLACK_MRKDWN
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.data_source import DataSource
from tripl.models.event_metric import EventMetric
from tripl.models.event_type import EventType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig
from tripl.tests._sqlite import add_parents_first
from tripl.worker.db import set_worker_session_factory
from tripl.worker.tasks import alert_flush

# Recent, hour-aligned UTC bucket matching persisted values.
_BUCKET = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
# Fires every minute, so any flush with a watermark in the past is due. Used
# wherever the test is about the flush mechanism rather than about cron itself.
_ALWAYS_DUE = "* * * * *"
# Fires once a day at 09:00; with a watermark of "just now" nothing is due.
_DAILY = "0 9 * * *"


def _seed(
    session: Session,
    *,
    cron: str | None,
    last_flushed_at: datetime | None = None,
    timezone: str = "UTC",
) -> tuple[ScanConfig, AlertDestination, AlertRule, EventType]:
    """A project with one scan, one destination, one rule and one event type."""
    project = Project(
        id=uuid.uuid4(),
        name="Digest",
        slug=f"digest-{uuid.uuid4().hex[:8]}",
        description="",
        timezone=timezone,
    )
    data_source = DataSource(
        id=uuid.uuid4(),
        name=f"DS {uuid.uuid4().hex[:8]}",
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
        name="Scan",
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
        id=uuid.uuid4(),
        project_id=project.id,
        name="page",
        display_name="Page",
        description="",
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
    add_parents_first(
        session, [project, data_source, config, settings, event_type, destination, rule]
    )
    session.commit()
    return config, destination, rule, event_type


def _fire_anomaly(
    session: Session,
    config: ScanConfig,
    event_type: EventType,
    *,
    actual: float,
    bucket: datetime | None = None,
) -> None:
    """Replace the scope's live anomaly, the way a recalculation would.

    The stored bucket goes in too: dispatch only treats a scope as a live
    candidate while the scan has metrics for it, so an anomaly with no
    EventMetric behind it is invisible to the alert path.
    """
    at = bucket or _BUCKET
    session.execute(
        MetricAnomaly.__table__.delete().where(MetricAnomaly.scan_config_id == config.id)
    )
    session.add(
        EventMetric(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            event_id=None,
            event_type_id=event_type.id,
            bucket=at,
            count=int(actual),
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
            bucket=at,
            direction="spike",
            actual_count=actual,
            expected_count=10.0,
            stddev=1.0,
            z_score=10.0,
        )
    )
    session.commit()


def _run_flush(
    monkeypatch: pytest.MonkeyPatch,
    factory: sessionmaker[Session],
    digests: list[list[str]] | None = None,
) -> tuple[dict[str, int], list[str]]:
    """Run one flush tick, capturing BOTH dispatch routes.

    `digests` collects the combined `send_alert_digest` calls. Every caller
    that does not pass one still asserts on the per-delivery list, so an
    accidental change of routing fails loudly instead of silently emptying it.
    """
    enqueued: list[str] = []
    from tripl.worker.tasks import alert_digest_send as digest_module
    from tripl.worker.tasks import alerts as alerts_module

    set_worker_session_factory(factory)
    monkeypatch.setattr(
        alerts_module.send_alert_delivery,
        "delay",
        lambda delivery_id: enqueued.append(delivery_id),
    )
    sink = digests if digests is not None else []
    monkeypatch.setattr(
        digest_module.send_alert_digest,
        "delay",
        lambda delivery_ids: sink.append(list(delivery_ids)),
    )
    return alert_flush.flush_due_alert_digests.run(), enqueued


def _add_rule(session: Session, destination: AlertDestination, name: str) -> AlertRule:
    rule = AlertRule(
        id=uuid.uuid4(),
        destination_id=destination.id,
        name=name,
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
    session.add(rule)
    session.commit()
    return rule


def slack_post(body: dict[str, object]) -> tuple[str, str]:
    """A posted Slack body as ``(message, message format)``, its escaping undone."""
    if body["mrkdwn"]:
        return str(body["text"]), ALERT_MESSAGE_FORMAT_SLACK_MRKDWN
    return html.unescape(str(body["text"])), ALERT_MESSAGE_FORMAT_PLAIN


def _run_digest(
    monkeypatch: pytest.MonkeyPatch,
    factory: sessionmaker[Session],
    delivery_ids: list[str],
    *,
    fail_with: Exception | None = None,
) -> tuple[dict[str, object], list[tuple[str, str]]]:
    """Run the combined send, capturing the outbound Slack calls."""
    from tripl.worker.tasks import alert_digest_send as digest_module
    from tripl.worker.tasks import alerts as alerts_module

    posts: list[tuple[str, str]] = []

    def fake_post(url: str, body: dict[str, object]) -> None:
        if fail_with is not None:
            raise fail_with
        posts.append(slack_post(body))

    set_worker_session_factory(factory)
    monkeypatch.setattr("tripl.outbound.http.post_json", fake_post)
    # The fixture stores a placeholder rather than a real encrypted webhook;
    # credential resolution is `send_alert_delivery`'s contract and is covered
    # there, so it is stubbed out of the way here.
    monkeypatch.setattr(
        alerts_module, "_resolve_slack_webhook", lambda destination: "https://hooks.slack.com/x"
    )
    return digest_module.send_alert_digest.run(delivery_ids), posts


def _digest_member(
    session,
    *,
    config,
    destination,
    rule,
    scope_name: str,
    created_at: datetime,
) -> AlertDelivery:
    """One `pending` digest member of ``destination``, carrying one item.

    The shape the flush mints: an ordinary delivery row whose only record of
    digest-ness is ``payload_snapshot["digest"]`` — the key ``send_alert_digest``
    actually reads. ``created_at`` is passed in rather than defaulted because
    the task orders its batch by it, and the defect under test only exists in
    one of the two orders.
    """
    delivery = AlertDelivery(
        id=uuid.uuid4(),
        project_id=config.project_id,
        scan_config_id=config.id,
        destination_id=destination.id,
        rule_id=rule.id,
        channel="slack",
        status="pending",
        matched_count=1,
        created_at=created_at,
        payload_snapshot={"digest": True},
    )
    session.add(delivery)
    session.add(
        AlertDeliveryItem(
            id=uuid.uuid4(),
            delivery_id=delivery.id,
            scope_type="event",
            scope_ref=f"event-{scope_name}",
            scope_name=scope_name,
            bucket=datetime(2026, 4, 11, 9, tzinfo=UTC),
            direction="drop",
            actual_count=15403,
            expected_count=32048,
            absolute_delta=16645,
            percent_delta=51.9,
            details_path=f"https://tripl.example.com/p/digest/monitoring/event/{uuid.uuid4()}",
        )
    )
    return delivery
