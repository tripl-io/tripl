"""Which findings of a collection become alert deliveries, and which close their state."""

import uuid
from datetime import UTC, datetime, timedelta

from _pytest.monkeypatch import MonkeyPatch
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.registry import set_adapter_factory
from tripl.core.analyzers.event_generator import GenerationResult
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.distribution_drift import DistributionDrift
from tripl.models.event import Event
from tripl.models.event_metric import EventMetric
from tripl.models.metric_breakdown_anomaly import MetricBreakdownAnomaly
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.release_regression import ReleaseRegression
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.models.schema_drift import SchemaDrift
from tripl.tests._fake_warehouse import FakeWarehouse
from tripl.tests._metrics_world import (
    _ANOMALY_BASE,
    _seed_alert_rule,
    _seed_anomaly_scan_state,
    _seed_drop_anomaly,
)
from tripl.tests._metrics_world import source_never_late as source_never_late
from tripl.worker.tasks.alerts import send_alert_delivery
from tripl.worker.tasks.metrics import dispatch as metrics_dispatch
from tripl.worker.tasks.metrics import signals as metrics_signals
from tripl.worker.tasks.metrics import tasks as metrics


def _arrange_alerting_collection(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> tuple[str, list[str]]:
    """A config whose next collection finds three anomalies one alert rule matches.

    Answers the config id and the list ``send_alert_delivery.delay`` appends to.
    """
    with sync_session_factory() as session:
        config, _event_type, _event = _seed_anomaly_scan_state(session, base=_ANOMALY_BASE)
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=config.project_id,
            type="slack",
            name="Main Slack",
            enabled=True,
            webhook_url_encrypted="secret",
        )
        rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            name="Main Rule",
            enabled=True,
            include_project_total=True,
            include_event_types=True,
            include_events=True,
            notify_on_spike=True,
            notify_on_drop=True,
            min_percent_delta=0,
            min_absolute_delta=0,
            min_expected_count=0,
            cooldown_minutes=1440,
        )
        session.add_all([destination, rule])
        session.commit()
        config_id = str(config.id)

    queued_delivery_ids: list[str] = []

    adapter = FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String"},
        count_rows=[
            (_ANOMALY_BASE + timedelta(hours=8), "Login", 10),
            (_ANOMALY_BASE + timedelta(hours=9), "Login", 10),
        ],
    )

    set_adapter_factory(lambda ds: adapter)
    # Two buckets of head-room for the ingestion-settling allowance; see
    # test_collect_metrics_recalculates_and_clears_metric_anomalies.
    monkeypatch.setattr(
        metrics, "_floor_to_interval", lambda dt, delta: _ANOMALY_BASE + timedelta(hours=13)
    )
    monkeypatch.setattr(metrics, "analyze_cardinality", lambda *args, **kwargs: object())
    monkeypatch.setattr(
        send_alert_delivery,
        "delay",
        lambda delivery_id: queued_delivery_ids.append(delivery_id),
    )

    def fake_generate_events(*args: object, **kwargs: object) -> GenerationResult:
        with sync_session_factory() as session:
            persisted_event = session.execute(select(Event)).scalar_one()
            return GenerationResult(
                columns_analyzed=1,
                col_meta={"event_name": {"is_json": False, "is_low": True}},
                events_by_name={"event_name=Login": persisted_event},
            )

    monkeypatch.setattr(metrics, "generate_events", fake_generate_events)

    return config_id, queued_delivery_ids


def test_collect_metrics_queues_alert_deliveries(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    config_id, queued_delivery_ids = _arrange_alerting_collection(sync_session_factory, monkeypatch)
    result = metrics.collect_metrics.run(config_id)

    assert result["alerts_queued"] == 1
    assert len(queued_delivery_ids) == 1

    with sync_session_factory() as session:
        deliveries = session.execute(select(AlertDelivery)).scalars().all()
        items = session.execute(select(AlertDeliveryItem)).scalars().all()
        assert len(deliveries) == 1
        assert deliveries[0].matched_count == 3
        assert len(items) == 3
        # Every item carries a group id — that id is the inbox handle, and an
        # item without one can never be acted on. One per SCOPE, so acting on
        # any of the three leaves the other two alerting.
        group_ids = {item.correlation_group_id for item in items}
        assert None not in group_ids
        assert len(group_ids) == 3


def test_a_failing_notification_producer_never_fails_the_collection(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """#259: the notification hooks (signals, then property drift) run last and
    best-effort — when they raise, the job still completes and the alert
    deliveries are still queued."""
    config_id, queued_delivery_ids = _arrange_alerting_collection(sync_session_factory, monkeypatch)
    with sync_session_factory() as session:
        job = ScanJob(
            id=uuid.uuid4(),
            scan_config_id=uuid.UUID(config_id),
            status=ScanJobStatus.pending.value,
        )
        session.add(job)
        session.commit()
        job_id = str(job.id)
    produced: list[str] = []

    def _boom(_session: Session, source: str, _subject: object) -> int:
        produced.append(source)
        raise RuntimeError("notifications unavailable")

    monkeypatch.setattr(metrics, "produce_notifications", _boom)

    result = metrics.collect_metrics.run(config_id, job_id)

    assert produced == ["signals", "property_drifts"]
    assert result["alerts_queued"] == 1
    assert len(queued_delivery_ids) == 1
    with sync_session_factory() as session:
        reloaded = session.get(ScanJob, uuid.UUID(job_id))
        assert reloaded is not None
        assert reloaded.status == ScanJobStatus.completed.value
        assert len(session.execute(select(AlertDelivery)).scalars().all()) == 1


def test_a_live_scope_alerts_on_the_newest_bucket_the_detector_may_emit(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A volume anomaly on a still-emitting scope has to reach dispatch.

    The detector withholds the newest ``settling_buckets`` of a series from
    emission (120 minutes / 1h grid = 2 buckets), so a scope that is still
    filling the freshest bucket can never carry an anomaly at or after its metric
    head. Classifying against the RAW head therefore only ever admitted scopes
    that had gone SILENT, whose head stops advancing: on prod all 16 event-scope
    alert items ever delivered carry actual_count 0.0 (x15) or 1.0.
    """
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session, base=_ANOMALY_BASE)
        _seed_alert_rule(session, config)
        head = _ANOMALY_BASE + timedelta(hours=9)
        # The settled head: two buckets back, exactly where _emission_end put
        # the newest emittable row.
        _seed_drop_anomaly(session, config, event, bucket=head - timedelta(hours=2))
        session.commit()

        active = metrics_signals._get_latest_active_anomalies(session, config)
        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)

        assert ("event", str(event.id)) in active
        assert len(delivery_ids) == 1
        item = session.execute(select(AlertDeliveryItem)).scalar_one()
        assert item.scope_ref == str(event.id)


def test_an_anomaly_older_than_the_settled_head_closes_its_alert_state(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The settled head is a shift, not a removal, of the freshness bar.

    A scope whose newest anomaly sits further back than the withheld buckets is
    no longer firing on the latest scan, so its AlertRuleState must still close
    rather than alert forever.
    """
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session, base=_ANOMALY_BASE)
        _seed_alert_rule(session, config)
        head = _ANOMALY_BASE + timedelta(hours=9)
        # One bucket behind the settled head.
        _seed_drop_anomaly(session, config, event, bucket=head - timedelta(hours=3))
        session.commit()

        active = metrics_signals._get_latest_active_anomalies(session, config)

        assert ("event", str(event.id)) not in active


_OUTAGE_ANCHOR = _ANOMALY_BASE - timedelta(days=5)


def _seed_aged_outage(
    session: Session,
    *,
    scan_alive: bool,
    actual_count: float = 0,
    expected_count: float = 10,
) -> tuple[ScanConfig, Event]:
    """One scope that went silent five days ago, on a scan that may still be alive.

    ``_seed_anomaly_scan_state`` lays the event's metric rows down at the anchor
    and nothing after — the shape ``_collapse_outage_runs`` leaves behind once it
    has announced an outage once (one anchor row at ``actual_count`` 0, never
    re-emitted). With ``scan_alive`` the SAME scan keeps collecting for its
    event-type scope right up to the present, so the collector is demonstrably
    alive and the silence belongs to the scope rather than to a switched-off scan.

    ``expected_count`` is what the anchor says the scope normally emits; the
    default is an ordinary baseline. Seeding it 0 describes a scope that was
    never expected to emit at all, which is not an outage.
    """
    config, event_type, event = _seed_anomaly_scan_state(session, base=_OUTAGE_ANCHOR)
    _seed_alert_rule(session, config)
    anchor = _OUTAGE_ANCHOR + timedelta(hours=9)

    if scan_alive:
        # A sibling scope of the same scan, still collecting now.
        for hour in range(3):
            session.add(
                EventMetric(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    event_id=None,
                    event_type_id=event_type.id,
                    bucket=_ANOMALY_BASE + timedelta(hours=hour),
                    count=10,
                )
            )

    anomaly = _seed_drop_anomaly(session, config, event, bucket=anchor)
    anomaly.actual_count = actual_count
    anomaly.expected_count = expected_count
    session.commit()
    return config, event


def test_an_outage_that_is_still_running_keeps_its_alert_state_open(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A live incident must not have its alert closed by the age of its own report.

    An outage is announced ONCE, at onset, and deliberately never re-emitted, so
    a scope that has been down for five days is described by a single five-day-old
    row. Judging that row by its own age closed the alert state at
    ``max(24h, 3 x interval)`` into an incident that was still running — while the
    Anomalies page, the sidebar badge, the metrics list and the drilldown all kept
    rendering it open, because they re-check the anchor against the series
    (``monitoring_utils._outage_is_still_running``). The monitor therefore read
    healthy during a live outage and ``_reopen_closed_incidents`` cleared the
    operator's inbox acknowledgement mid-incident.

    The worker never carried that re-check. It was an unported gap, not a
    deliberate divergence: this is exactly the population the re-check is defined
    for (count-shaped, scan-backed), and both of its inputs were already in hand.
    """
    with sync_session_factory() as session:
        config, event = _seed_aged_outage(session, scan_alive=True)

        active = metrics_signals._get_latest_active_anomalies(session, config)

        assert ("event", str(event.id)) in active


def test_an_outage_on_a_scan_that_stopped_collecting_still_closes(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The cap the re-check must not remove.

    A switched-off collector and a dead event look identical from the stored
    data, so the re-check only holds a signal open while the SCAN is provably
    still collecting for something. Without this, the wall-clock cap that stops a
    decommissioned scan pinning its final anomaly red forever would be gone — and
    on the alert path that means a rule that never stops firing.
    """
    with sync_session_factory() as session:
        config, event = _seed_aged_outage(session, scan_alive=False)

        active = metrics_signals._get_latest_active_anomalies(session, config)

        assert ("event", str(event.id)) not in active


def test_an_aged_spike_is_not_held_open_by_the_outage_recheck(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Only silence earns the re-check — a burned-out spike still ages out.

    The anchor row has to SAY the scope was at zero. A scope that emitted
    something has a series that can age its own report out normally, and holding
    every stale anomaly open on a live scan would keep alert state open for every
    scope that ever fired.
    """
    with sync_session_factory() as session:
        config, event = _seed_aged_outage(session, scan_alive=True, actual_count=7)

        active = metrics_signals._get_latest_active_anomalies(session, config)

        assert ("event", str(event.id)) not in active


def test_a_zero_baseline_anchor_is_not_held_open_by_the_outage_recheck(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The anchor also has to say there was something to LOSE.

    A scope expected to emit nothing and emitting nothing is not an incident, and
    it is the shape this re-check alone can end: an empty scope stores no metric
    rows, so its head never advances past the anchor and the latest-scan branch
    stays true for the life of the deployment.

    Pinned on the WORKER path as well as the display one because this is the same
    predicate reached through a different caller, and the two paths have already
    drifted twice — each time by one side gaining
    an input the other did not.
    """
    with sync_session_factory() as session:
        config, event = _seed_aged_outage(session, scan_alive=True, expected_count=0)

        active = metrics_signals._get_latest_active_anomalies(session, config)

        assert ("event", str(event.id)) not in active


def test_a_zero_baseline_spike_that_is_still_live_keeps_alerting(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """And a real move off a zero baseline still reaches dispatch.

    The trap: "expected 0" alone must not close anything. A scope
    that started emitting where it never had is a genuine observation, judged on
    freshness like any other signal — here on the newest bucket the detector may
    emit, which is what a live scope carries.
    """
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session, base=_ANOMALY_BASE)
        _seed_alert_rule(session, config)
        head = _ANOMALY_BASE + timedelta(hours=9)
        anomaly = _seed_drop_anomaly(session, config, event, bucket=head - timedelta(hours=2))
        anomaly.actual_count = 7
        anomaly.expected_count = 0
        anomaly.direction = "spike"
        session.commit()

        active = metrics_signals._get_latest_active_anomalies(session, config)

        assert ("event", str(event.id)) in active


def test_an_aged_ongoing_outage_leaves_the_run_delta_but_not_alerting(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The one divergence between the two signal paths that is deliberate.

    ``_get_visible_signal_scope_keys`` answers "what did THIS RUN change", which
    is a different question from "what is open in the project". An outage
    announced in an earlier run is not new in this one, so it leaves the run
    delta at the freshness horizon while staying an open alert candidate and
    staying listed on the Anomalies page.

    Pinned because the divergence was previously only a comment. Giving this set
    the outage re-check too would make ``signals_removed`` stop naming a scope
    the page still lists — the opposite of what its docstring promises — so the
    next attempt to "unify" the two has to break this test to do it.
    """
    with sync_session_factory() as session:
        config, event = _seed_aged_outage(session, scan_alive=True)
        key = ("event", str(event.id))

        assert key in metrics_signals._get_latest_active_anomalies(session, config)
        assert key not in metrics_signals._get_visible_signal_scope_keys(session, config.id)


def test_telegram_deliveries_are_chunked_below_the_message_ceiling(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Telegram 400s on a body over 4096 chars, and a failed send is retried forever.

    ``last_notified_at`` is stamped only on success while the re-send gate treats
    NULL as "never told them", so the 14-item / 4154-char delivery that surfaced
    this was rebuilt on every collection. Chunking keeps every item — a truncated
    delivery would drop scopes the operator never hears about.
    """
    item_count = 14
    with sync_session_factory() as session:
        config, event_type, _event = _seed_anomaly_scan_state(session)
        _seed_alert_rule(session, config, destination_type="telegram", include_schema_drifts=True)
        for index in range(item_count):
            session.add(
                SchemaDrift(
                    id=uuid.uuid4(),
                    event_type_id=event_type.id,
                    scan_config_id=config.id,
                    field_name=f"payload.f{index}",
                    drift_type="new_field",
                    observed_type="String",
                    declared_type=None,
                    sample_value="x",
                    detected_at=datetime.now(UTC),
                )
            )
        session.commit()

        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)

        deliveries = session.execute(select(AlertDelivery)).scalars().all()
        items = session.execute(select(AlertDeliveryItem)).scalars().all()

    assert len(delivery_ids) == 2
    assert sorted(delivery.matched_count for delivery in deliveries) == [6, 8]
    # Nothing is dropped: every drift still reaches the operator, and each chunk
    # stamps last_notified_at for its own items when it lands.
    assert len(items) == item_count
    assert len({item.scope_ref for item in items}) == item_count


def test_non_telegram_channels_keep_one_delivery_per_rule(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Only Telegram has the 4096-char ceiling.

    Chunking jira/linear would file duplicate issues, and Slack/email/webhook
    have no comparable limit, so the ceiling is keyed on the channel.
    """
    with sync_session_factory() as session:
        config, event_type, _event = _seed_anomaly_scan_state(session)
        _seed_alert_rule(session, config, destination_type="slack", include_schema_drifts=True)
        for index in range(14):
            session.add(
                SchemaDrift(
                    id=uuid.uuid4(),
                    event_type_id=event_type.id,
                    scan_config_id=config.id,
                    field_name=f"payload.f{index}",
                    drift_type="new_field",
                    observed_type="String",
                    declared_type=None,
                    sample_value="x",
                    detected_at=datetime.now(UTC),
                )
            )
        session.commit()

        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        delivery = session.execute(select(AlertDelivery)).scalar_one()

    assert len(delivery_ids) == 1
    assert delivery.matched_count == 14


def test_breakdown_anomalies_do_not_queue_alert_deliveries(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session)
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=config.project_id,
            type="slack",
            name="Main Slack",
            enabled=True,
            webhook_url_encrypted="secret",
        )
        rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            name="Main Rule",
            enabled=True,
            include_project_total=True,
            include_event_types=True,
            include_events=True,
            notify_on_spike=True,
            notify_on_drop=True,
            min_percent_delta=0,
            min_absolute_delta=0,
            min_expected_count=0,
            cooldown_minutes=1440,
        )
        session.add_all([destination, rule])
        session.add(
            MetricBreakdownAnomaly(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                scope_type="event",
                scope_ref=str(event.id),
                event_id=event.id,
                event_type_id=None,
                bucket=datetime(2026, 1, 1, 11),
                breakdown_column="country",
                breakdown_value="US",
                is_other=False,
                actual_count=0,
                expected_count=10,
                stddev=1,
                z_score=-10,
                direction="drop",
            )
        )
        session.commit()

        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)

        assert delivery_ids == []
        assert session.execute(select(AlertDelivery)).scalars().all() == []


def test_schema_drifts_queue_alert_deliveries(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        config, event_type, _event = _seed_anomaly_scan_state(session)
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=config.project_id,
            type="slack",
            name="Main Slack",
            enabled=True,
            webhook_url_encrypted="secret",
        )
        rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            name="Schema Rule",
            enabled=True,
            include_project_total=False,
            include_event_types=False,
            include_events=False,
            include_schema_drifts=True,
            notify_on_spike=True,
            notify_on_drop=False,
            min_percent_delta=999,
            min_absolute_delta=999,
            min_expected_count=999,
            cooldown_minutes=1440,
        )
        drift = SchemaDrift(
            id=uuid.uuid4(),
            event_type_id=event_type.id,
            scan_config_id=config.id,
            field_name="payload.extra",
            drift_type="new_field",
            observed_type="String",
            declared_type=None,
            sample_value="TASK-123",
            detected_at=datetime.now(UTC),
        )
        session.add_all([destination, rule, drift])
        session.commit()

        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)

        assert len(delivery_ids) == 1
        delivery = session.execute(select(AlertDelivery)).scalar_one()
        item = session.execute(select(AlertDeliveryItem)).scalar_one()
        assert delivery.matched_count == 1
        assert item.scope_type == "schema"
        assert item.scope_ref == str(drift.id)
        assert item.scope_name == f"{event_type.display_name}.payload.extra"
        assert item.drift_field == "payload.extra"
        assert item.drift_type == "new_field"
        assert item.sample_value == "TASK-123"


def test_distribution_drifts_queue_alert_deliveries(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        config, event_type, _event = _seed_anomaly_scan_state(session)
        # The lone drift row is the newest bucket; with no settling allowance it
        # is the one judged (the hold is tested in test_distribution_drift_settling).
        anomaly_settings = session.execute(
            select(ProjectAnomalySettings).where(
                ProjectAnomalySettings.project_id == config.project_id
            )
        ).scalar_one()
        anomaly_settings.anomaly_ingestion_settling_minutes = 0
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=config.project_id,
            type="slack",
            name="Main Slack",
            enabled=True,
            webhook_url_encrypted="secret",
        )
        rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            name="Distribution Rule",
            enabled=True,
            include_project_total=False,
            include_event_types=False,
            include_events=False,
            include_schema_drifts=False,
            include_distribution_drifts=True,
            notify_on_spike=True,
            notify_on_drop=False,
            min_percent_delta=999,
            min_absolute_delta=999,
            min_expected_count=999,
            cooldown_minutes=1440,
        )
        drift = DistributionDrift(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            event_type_id=event_type.id,
            field_name="platform",
            bucket=datetime(2026, 1, 1, 11),
            psi=0.42,
            band="significant",
            baseline_total=1000,
            current_total=1000,
            top_movers=[
                {
                    "value": "ios",
                    "baseline_share": 0.5,
                    "current_share": 0.9,
                    "contribution": 0.25,
                }
            ],
        )
        session.add_all([destination, rule, drift])
        session.commit()

        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)

        assert len(delivery_ids) == 1
        delivery = session.execute(select(AlertDelivery)).scalar_one()
        item = session.execute(select(AlertDeliveryItem)).scalar_one()
        assert delivery.matched_count == 1
        assert item.scope_type == "distribution"
        assert item.scope_name == f"{event_type.display_name}.platform"
        assert item.drift_field == "platform"
        assert item.drift_type == "distribution_shift"
        assert item.sample_value is not None
        assert "psi=0.420" in item.sample_value


def test_release_regressions_queue_alert_deliveries(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session)
        config.app_version_column = "app_version"
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=config.project_id,
            type="slack",
            name="Main Slack",
            enabled=True,
            webhook_url_encrypted="secret",
        )
        rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            name="Release Rule",
            enabled=True,
            include_project_total=False,
            include_event_types=False,
            # Generic event anomalies are off — only the dedicated regression
            # toggle should drive this delivery.
            include_events=False,
            include_schema_drifts=False,
            include_distribution_drifts=False,
            include_release_regressions=True,
            notify_on_spike=False,
            notify_on_drop=True,
            # High numeric thresholds prove they are skipped for regressions.
            min_percent_delta=999,
            min_absolute_delta=999,
            min_expected_count=999,
            cooldown_minutes=1440,
        )
        regression = ReleaseRegression(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            scope_type="event",
            scope_ref=str(event.id),
            event_id=event.id,
            event_type_id=None,
            app_version_column="app_version",
            version="2.1.0",
            previous_version="2.0.0",
            kind="missing",
            observed_count=0,
            expected_count=200.0,
            ratio=0.0,
            share_prev=0.1,
            share_new=0.0,
            release_share=0.33,
            window_from=datetime(2026, 1, 1, 10),
            window_to=datetime(2026, 1, 1, 11),
        )
        session.add_all([destination, rule, regression])
        session.commit()
        event_name = event.name

        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)

        assert len(delivery_ids) == 1
        delivery = session.execute(select(AlertDelivery)).scalar_one()
        item = session.execute(select(AlertDeliveryItem)).scalar_one()
        assert delivery.matched_count == 1
        assert item.scope_type == "release_regression"
        assert item.scope_name == event_name  # resolved to the event, not a UUID
        assert item.direction == "drop"
        assert item.drift_field == "2.1.0"
        assert item.drift_type == "missing"
        assert item.sample_value == "2.0.0"
        assert item.actual_count == 0
        assert item.expected_count == 200


def test_release_regression_candidates_inert_without_version_column(
    sync_session_factory: sessionmaker[Session],
) -> None:
    from tripl.worker.tasks.metrics.signals import _get_active_release_regression_candidates

    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session)
        # No app_version_column: a stray row must never surface as a candidate.
        session.add(
            ReleaseRegression(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                scope_type="event",
                scope_ref=str(event.id),
                event_id=event.id,
                event_type_id=None,
                app_version_column="app_version",
                version="2.1.0",
                previous_version="2.0.0",
                kind="missing",
                observed_count=0,
                expected_count=200.0,
                ratio=0.0,
                share_prev=0.1,
                share_new=0.0,
                release_share=0.33,
                window_from=datetime(2026, 1, 1, 10),
                window_to=datetime(2026, 1, 1, 11),
            )
        )
        session.commit()
        assert _get_active_release_regression_candidates(session, config) == {}
