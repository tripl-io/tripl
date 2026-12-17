"""A digest line stands for one incident, and says how long it ran and where it peaked.

The digest buffer keeps one row per scope and direction. It used to overwrite
that row's bucket and numbers on every collection, so a 14:00–16:00 spike
shipped as "▲ 16:00 … <the 16:00 reading>", and two separate spikes of one scope
inside one window (11:00 and 20:00) shipped as the 20:00 one alone. The row now
also keeps the current run's first bucket, the peak bucket with its reading,
and how many anomalous buckets and separate runs the window saw; the delivered
item snapshots them, and the line reads "▲ 14:00–16:00 (3h) … , peak 15:00".

Event names are invented.
"""

from __future__ import annotations

import importlib.util
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.alert_templates import ALERT_MESSAGE_FORMAT_PLAIN, ALERT_MESSAGE_FORMAT_SLACK_MRKDWN
from tripl.alert_timeline import bucket_clock, duration_label
from tripl.alerting_matching import DriftAlertCandidate
from tripl.core.bucketing import to_utc
from tripl.core.intervals import IntervalUnit
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.alert_pending_item import AlertPendingItem
from tripl.models.alert_rule import AlertRule
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.tests.test_alert_digest_delivery import (
    _ALWAYS_DUE,
    _BUCKET,
    _DAILY,
    _fire_anomaly,
    _run_flush,
    _seed,
    sync_session_factory,  # noqa: F401  (fixture)
)
from tripl.worker.tasks import alerts_messages as am
from tripl.worker.tasks.metrics import dispatch as metrics_dispatch

# The buffer's ``updated_at`` — a fresh insert takes the database clock, a
# re-offer takes this value — and the flush sweeps rows older than 14 days by
# the real clock. A fixed date here aged the re-offered rows out of the buffer
# two weeks after it was written, so it follows the clock instead.
_NOW = datetime.now(UTC).replace(microsecond=0)

# ── buffering ─────────────────────────────────────────────────────────────


def _offer(
    session: Session,
    config: ScanConfig,
    destination: AlertDestination,
    rule: AlertRule,
    *,
    bucket: datetime,
    actual: float,
    expected: float = 100.0,
    direction: str = "spike",
    scope_ref: str = "ref-cart_opened",
    scope_name: str = "cart_opened",
    scope_type: str = "event",
) -> None:
    """One collection offering one scope's latest anomaly to the buffer."""
    # Dispatch buffers only what the rule matches, and the flush re-matches
    # against the saved rule, so the rule must take the scope offered here.
    if scope_type == "event":
        rule.include_events = True
    candidate = DriftAlertCandidate(
        id=uuid.uuid4(),
        scan_config_id=config.id,
        scope_type=scope_type,
        scope_ref=scope_ref,
        event_id=None,
        event_type_id=None,
        bucket=bucket,
        direction=direction,
        actual_count=actual,
        expected_count=expected,
        drift_field=None,
        drift_type=None,
        sample_value=None,
    )
    group_id = metrics_dispatch._correlation_group_id(
        scan_config_id=metrics_dispatch._scope_partition_id(scope_type, config_id=config.id),
        rule_id=rule.id,
        scope_type=scope_type,
        scope_ref=scope_ref,
        direction=direction,
    )
    metrics_dispatch._buffer_pending_items(
        session,
        config,
        rule=rule,
        destination=destination,
        anomalies=[candidate],
        scope_names={(scope_type, scope_ref): scope_name},
        correlation_by_anomaly={id(candidate): group_id},
        scan_job_id=None,
        now=_NOW,
    )
    session.commit()


def _row(session: Session) -> AlertPendingItem:
    session.expire_all()
    return session.execute(select(AlertPendingItem)).scalars().one()


def _utc(moment: datetime | None) -> datetime | None:
    return None if moment is None else to_utc(moment)


def test_a_run_keeps_its_first_bucket_and_its_peak_across_collections(
    sync_session_factory: sessionmaker[Session],  # noqa: F811
) -> None:
    """14:00, 15:00 (the peak), 16:00: the row's latest is 16:00, its run 14:00."""
    start = datetime(2026, 11, 26, 14, tzinfo=UTC)
    with sync_session_factory() as session:
        config, destination, rule, _event_type = _seed(session, cron=_DAILY)
        for hour, actual in ((0, 300.0), (1, 900.0), (2, 400.0)):
            _offer(
                session,
                config,
                destination,
                rule,
                bucket=start + timedelta(hours=hour),
                actual=actual,
            )

        row = _row(session)
        assert _utc(row.bucket) == start + timedelta(hours=2)
        assert row.actual_count == 400.0, "the latest reading is still the row's own"
        assert _utc(row.run_started_at) == start
        assert _utc(row.peak_bucket) == start + timedelta(hours=1)
        assert (row.peak_actual_count, row.peak_expected_count) == (900.0, 100.0)
        assert row.anomalous_bucket_count == 3
        assert row.episode_count == 1


def test_re_collecting_one_bucket_counts_it_once_and_takes_its_newer_reading(
    sync_session_factory: sessionmaker[Session],  # noqa: F811
) -> None:
    start = datetime(2026, 11, 26, 14, tzinfo=UTC)
    with sync_session_factory() as session:
        config, destination, rule, _event_type = _seed(session, cron=_DAILY)
        _offer(session, config, destination, rule, bucket=start, actual=300.0)
        # Late data lands in the same hour: smaller, but it is that hour's truth.
        _offer(session, config, destination, rule, bucket=start, actual=250.0)

        row = _row(session)
        assert row.anomalous_bucket_count == 1
        assert row.episode_count == 1
        assert row.observation_count == 2
        assert row.peak_actual_count == 250.0


def test_a_gap_starts_a_new_episode_and_the_span_follows_the_latest_run(
    sync_session_factory: sessionmaker[Session],  # noqa: F811
) -> None:
    """11:00–12:00, quiet, then 20:00: two episodes on one line, span 20:00 alone."""
    with sync_session_factory() as session:
        config, destination, rule, _event_type = _seed(session, cron=_DAILY)
        day = datetime(2026, 11, 26, tzinfo=UTC)
        for hour, actual in ((11, 900.0), (12, 300.0), (20, 400.0)):
            _offer(
                session,
                config,
                destination,
                rule,
                bucket=day + timedelta(hours=hour),
                actual=actual,
            )

        row = _row(session)
        assert row.episode_count == 2
        assert row.anomalous_bucket_count == 3
        assert _utc(row.run_started_at) == day + timedelta(hours=20)
        # The peak is the window's, not the latest run's.
        assert _utc(row.peak_bucket) == day + timedelta(hours=11)
        assert row.peak_actual_count == 900.0


def test_the_gap_is_measured_in_the_scan_s_own_interval(
    sync_session_factory: sessionmaker[Session],  # noqa: F811
) -> None:
    """On a daily scan, two consecutive days are one run, not two episodes."""
    with sync_session_factory() as session:
        config, destination, rule, _event_type = _seed(session, cron=_DAILY)
        config.interval = "1d"
        session.commit()
        day = datetime(2026, 11, 24, tzinfo=UTC)
        for offset in range(3):
            _offer(
                session,
                config,
                destination,
                rule,
                bucket=day + timedelta(days=offset),
                actual=500.0,
            )

        row = _row(session)
        assert row.episode_count == 1
        assert row.anomalous_bucket_count == 3
        assert _utc(row.run_started_at) == day


def test_a_drop_peaks_at_its_deepest_bucket(
    sync_session_factory: sessionmaker[Session],  # noqa: F811
) -> None:
    start = datetime(2026, 11, 26, 14, tzinfo=UTC)
    with sync_session_factory() as session:
        config, destination, rule, _event_type = _seed(session, cron=_DAILY)
        for hour, actual in ((0, 60.0), (1, 5.0), (2, 40.0)):
            _offer(
                session,
                config,
                destination,
                rule,
                bucket=start + timedelta(hours=hour),
                actual=actual,
                direction="drop",
            )

        row = _row(session)
        assert _utc(row.peak_bucket) == start + timedelta(hours=1)
        assert row.peak_actual_count == 5.0


def test_a_bucket_with_a_baseline_outranks_one_without(
    sync_session_factory: sessionmaker[Session],  # noqa: F811
) -> None:
    """A zero-baseline hour would turn the line "new" and drop it out of up/down."""
    start = datetime(2026, 11, 26, 14, tzinfo=UTC)
    with sync_session_factory() as session:
        config, destination, rule, _event_type = _seed(session, cron=_DAILY)
        _offer(session, config, destination, rule, bucket=start, actual=150.0)
        _offer(
            session,
            config,
            destination,
            rule,
            bucket=start + timedelta(hours=1),
            actual=5_000.0,
            expected=0.0,
        )

        row = _row(session)
        assert _utc(row.peak_bucket) == start
        assert row.peak_expected_count == 100.0


def test_the_collection_path_buffers_the_span_too(
    sync_session_factory: sessionmaker[Session],  # noqa: F811
) -> None:
    """The same through ``_prepare_alert_deliveries``, which picks each scope's
    newest anomaly per collection: three collections, three consecutive hours."""
    with sync_session_factory() as session:
        config, _destination, _rule, event_type = _seed(session, cron=_DAILY)
        first = _BUCKET - timedelta(hours=2)
        for hour, actual in ((0, 200.0), (1, 999.0), (2, 300.0)):
            _fire_anomaly(
                session, config, event_type, actual=actual, bucket=first + timedelta(hours=hour)
            )
            metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
            session.commit()

        row = _row(session)
        assert _utc(row.run_started_at) == first
        assert _utc(row.peak_bucket) == first + timedelta(hours=1)
        assert row.peak_actual_count == 999.0
        assert row.anomalous_bucket_count == 3


# ── flushing ──────────────────────────────────────────────────────────────


def test_the_delivered_item_carries_the_peak_and_the_span(
    sync_session_factory: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = datetime(2026, 11, 26, 14, tzinfo=UTC)
    with sync_session_factory() as session:
        config, destination, rule, _event_type = _seed(
            session, cron=_ALWAYS_DUE, last_flushed_at=datetime.now(UTC) - timedelta(hours=2)
        )
        for hour, actual in ((0, 300.0), (1, 900.0), (2, 400.0)):
            _offer(
                session,
                config,
                destination,
                rule,
                bucket=start + timedelta(hours=hour),
                actual=actual,
            )

    result, _enqueued = _run_flush(monkeypatch, sync_session_factory)
    assert result["deliveries"] == 1

    with sync_session_factory() as session:
        item = session.execute(select(AlertDeliveryItem)).scalars().one()
        assert _utc(item.bucket) == start + timedelta(hours=1), "the line's time is its peak"
        assert (item.actual_count, item.expected_count) == (900.0, 100.0)
        assert item.percent_delta == pytest.approx(800.0)
        assert _utc(item.span_from) == start
        assert _utc(item.span_to) == start + timedelta(hours=2)
        assert item.anomalous_buckets == 3
        assert item.episodes == 1


def test_a_one_bucket_incident_is_delivered_as_before(
    sync_session_factory: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config, destination, rule, _event_type = _seed(
            session, cron=_ALWAYS_DUE, last_flushed_at=datetime.now(UTC) - timedelta(hours=2)
        )
        _offer(session, config, destination, rule, bucket=_BUCKET, actual=300.0)

    _run_flush(monkeypatch, sync_session_factory)

    with sync_session_factory() as session:
        item = session.execute(select(AlertDeliveryItem)).scalars().one()
        assert _utc(item.bucket) == _BUCKET
        assert item.actual_count == 300.0
        assert _utc(item.span_from) == _utc(item.span_to) == _BUCKET
        assert (item.anomalous_buckets, item.episodes) == (1, 1)


def test_an_immediate_delivery_leaves_the_span_empty(
    sync_session_factory: sessionmaker[Session],  # noqa: F811
) -> None:
    with sync_session_factory() as session:
        config, _destination, _rule, event_type = _seed(session, cron=None)
        _fire_anomaly(session, config, event_type, actual=200.0)
        metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        session.commit()

        item = session.execute(select(AlertDeliveryItem)).scalars().one()
        assert (item.span_from, item.span_to, item.anomalous_buckets, item.episodes) == (
            None,
            None,
            None,
            None,
        )


def test_the_headline_s_worst_is_ranked_by_the_peak(
    sync_session_factory: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A scope that peaked at +3900% and is back near +100% is still the worst.

    Ranked by its latest reading it would lose to a steady +400% elsewhere.
    """
    start = _BUCKET - timedelta(hours=1)
    with sync_session_factory() as session:
        config, destination, rule, _event_type = _seed(
            session, cron=_ALWAYS_DUE, last_flushed_at=datetime.now(UTC) - timedelta(hours=2)
        )
        _offer(session, config, destination, rule, bucket=start, actual=4_000.0)
        _offer(session, config, destination, rule, bucket=_BUCKET, actual=200.0)
        _offer(
            session,
            config,
            destination,
            rule,
            bucket=_BUCKET,
            actual=500.0,
            scope_ref="ref-search_used",
            scope_name="search_used",
        )

    _run_flush(monkeypatch, sync_session_factory)

    with sync_session_factory() as session:
        items = list(session.execute(select(AlertDeliveryItem)).scalars().all())
        assert "worst cart_opened up 3900%" in am._digest_headline(items, len(items))


# ── rendering ─────────────────────────────────────────────────────────────


def _item(
    *,
    bucket: datetime,
    actual: float = 581.0,
    expected: float = 110.4,
    span: tuple[datetime, datetime] | None = None,
    episodes: int | None = None,
    name: str = "cart_opened",
    direction: str = "spike",
) -> AlertDeliveryItem:
    return AlertDeliveryItem(
        id=uuid.uuid4(),
        delivery_id=uuid.uuid4(),
        scope_type="event",
        scope_ref=f"ref-{name}",
        scope_name=name,
        bucket=bucket,
        direction=direction,
        actual_count=actual,
        expected_count=expected,
        absolute_delta=abs(actual - expected),
        percent_delta=abs(actual - expected) / expected * 100,
        details_path=None,
        monitoring_path=None,
        correlation_group_id=uuid.uuid4(),
        span_from=span[0] if span else None,
        span_to=span[1] if span else None,
        anomalous_buckets=None,
        episodes=episodes,
    )


def _render(
    items: list[AlertDeliveryItem],
    *,
    interval: str = "1h",
    zone: str = "UTC",
    message_format: str = ALERT_MESSAGE_FORMAT_PLAIN,
    items_template: str | None = None,
) -> list[str]:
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
    fixtures: dict[str, Any] = {
        "delivery": delivery,
        "destination": destination,
        "rule": rule,
        "scan_name": "App events",
        "project": Project(id=delivery.project_id, name="shop", slug="shop", description=""),
    }
    text, _fmt = am._render_delivery_message(
        **fixtures,
        digest=True,
        project_timezone=zone,
        bucket_intervals={item.id: interval for item in items},
    )
    return text.splitlines()


_DAY = datetime(2026, 11, 26, tzinfo=UTC)


def _hour(hour: int) -> datetime:
    return _DAY + timedelta(hours=hour)


def test_an_hourly_run_reads_as_a_span_with_its_peak() -> None:
    item = _item(bucket=_hour(15), span=(_hour(14), _hour(16)))
    lines = _render([item])
    assert "▲ 14:00–16:00 (3h) cart_opened 581 vs 110.4 (426.3%), peak 15:00" in lines


def test_separate_episodes_are_counted_on_the_line() -> None:
    item = _item(bucket=_hour(11), span=(_hour(20), _hour(20)), episodes=2)
    lines = _render([item])
    assert "▲ 20:00 cart_opened 581 vs 110.4 (426.3%), peak 11:00 · 2 episodes" in lines


def test_a_one_hour_incident_renders_exactly_as_before() -> None:
    """Same line with a one-bucket span as with no span at all (an old row)."""
    with_span = _item(bucket=_hour(15), span=(_hour(15), _hour(15)), episodes=1)
    without = _item(bucket=_hour(15))
    assert _render([with_span]) == _render([without])
    assert "▲ 15:00 cart_opened 581 vs 110.4 (426.3%)" in _render([with_span])


def test_a_daily_run_prints_dates_and_no_time_of_day() -> None:
    item = _item(
        bucket=datetime(2026, 11, 25, tzinfo=UTC),
        span=(datetime(2026, 11, 24, tzinfo=UTC), datetime(2026, 11, 26, tzinfo=UTC)),
    )
    lines = _render([item], interval="1d", zone="America/Los_Angeles")
    assert "▲ Nov 24–Nov 26 (3d) cart_opened 581 vs 110.4 (426.3%), peak Nov 25" in lines
    assert not any(":00" in line for line in lines)


def test_a_run_across_midnight_carries_dates_in_the_project_zone() -> None:
    item = _item(
        bucket=_hour(23) - timedelta(days=1), span=(_hour(22) - timedelta(days=1), _hour(1))
    )
    lines = _render([item], zone="UTC")
    assert (
        "▲ Nov 25 22:00–Nov 26 01:00 (4h) cart_opened 581 vs 110.4 (426.3%), peak Nov 25 23:00"
        in lines
    )
    # The window line covers the whole run, not only the peak.
    assert "Nov 25 22:00 – Nov 26 01:00 UTC" in lines


def test_a_saved_custom_template_keeps_bucket_label_as_the_peak() -> None:
    item = _item(bucket=_hour(15), span=(_hour(14), _hour(16)))
    lines = _render([item], items_template="${bucket_label} ${scope_name} ${actual_count}")
    assert "15:00 cart_opened 581" in lines


def test_a_drift_line_has_no_peak_but_counts_its_episodes() -> None:
    """A drift went neither up nor down, so it has no peak to name; it can still
    recur in separate runs inside one window, and ``${episodes_label}`` says so.
    The docs once claimed both were empty on a drift line."""
    item = _item(bucket=_hour(20), span=(_hour(19), _hour(20)), episodes=2)
    item.scope_type = "distribution"
    lines = _render([item], items_template="${span_label}|${peak_label}|${episodes_label}")
    assert "19:00–20:00 (2h)|| · 2 episodes" in lines


def test_the_webhook_item_carries_the_span_beside_the_peak() -> None:
    """``bucket`` on a digest item is the peak, so the webhook body must say
    which run it belongs to; it used to drop the span and leave a consumer
    reading ``bucket`` as the latest hour with nothing to explain it."""
    item = _item(bucket=_hour(15), span=(_hour(14), _hour(16)), episodes=2)
    item.anomalous_buckets = 4
    payload = am._webhook_item_payload(item)
    assert payload["bucket"] == _hour(15).isoformat()
    assert payload["actual_count"] == 581.0
    assert payload["span_from"] == _hour(14).isoformat()
    assert payload["span_to"] == _hour(16).isoformat()
    assert (payload["anomalous_buckets"], payload["episodes"]) == (4, 2)


def test_an_immediate_webhook_item_has_no_span() -> None:
    payload = am._webhook_item_payload(_item(bucket=_hour(15)))
    assert payload["bucket"] == _hour(15).isoformat()
    assert [payload[key] for key in ("span_from", "span_to", "anomalous_buckets", "episodes")] == [
        None,
        None,
        None,
        None,
    ]


def test_the_span_variables_render_on_a_link_format() -> None:
    item = _item(bucket=_hour(15), span=(_hour(14), _hour(16)), episodes=3)
    lines = _render([item], message_format=ALERT_MESSAGE_FORMAT_SLACK_MRKDWN)
    assert any(
        line.startswith("▲ 14:00–16:00 (3h) cart_opened")
        and line.endswith(", peak 15:00 · 3 episodes")
        for line in lines
    )


@pytest.mark.parametrize(
    ("minutes", "unit", "expected"),
    [
        (45, IntervalUnit.minute, "45m"),
        (60, IntervalUnit.minute, "1h"),
        (180, IntervalUnit.hour, "3h"),
        (3 * 24 * 60, IntervalUnit.day, "3d"),
        (14 * 24 * 60, IntervalUnit.week, "2w"),
    ],
)
def test_a_run_s_length_is_written_in_its_interval_s_unit(
    minutes: int, unit: IntervalUnit, expected: str
) -> None:
    assert duration_label(timedelta(minutes=minutes), unit) == expected


def test_a_drift_has_no_peak() -> None:
    drift = _item(bucket=_hour(15), span=(_hour(14), _hour(16)))
    drift.scope_type = "schema"
    assert bucket_clock([drift], "UTC").peak_label(drift) == ""


# ── migration ─────────────────────────────────────────────────────────────

_MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "alembic"
    / "versions"
    / "a8c0e2f4b6d9_alert_item_span_and_peak.py"
)


def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("_alert_item_span_and_peak", _MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_migration_backfills_buffered_rows_and_round_trips() -> None:
    engine = sa.create_engine("sqlite://")
    metadata = sa.MetaData()
    pending = sa.Table(
        "alert_pending_items",
        metadata,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("bucket", sa.DateTime(timezone=True)),
        sa.Column("actual_count", sa.Float()),
        sa.Column("expected_count", sa.Float()),
    )
    sa.Table(
        "alert_delivery_items",
        metadata,
        sa.Column("id", sa.Integer(), primary_key=True),
    )
    metadata.create_all(engine)
    bucket = datetime(2026, 11, 26, 14)
    with engine.begin() as conn:
        conn.execute(
            pending.insert(),
            [
                {"id": 1, "bucket": bucket, "actual_count": 300.0, "expected_count": 100.0},
                {"id": 2, "bucket": bucket, "actual_count": 9.0, "expected_count": 0.0},
            ],
        )
        with Operations.context(MigrationContext.configure(conn)):
            _migration().upgrade()
        rows = {
            row.id: row
            for row in conn.execute(sa.text("SELECT * FROM alert_pending_items")).mappings()
        }
        assert rows[1]["peak_actual_count"] == 300.0
        assert rows[1]["peak_score"] == pytest.approx(2.0)
        assert rows[1]["anomalous_bucket_count"] == 1
        assert rows[1]["episode_count"] == 1
        assert rows[1]["run_started_at"] is not None
        assert rows[2]["peak_score"] == pytest.approx(-0.1)
        item_columns = {
            column["name"] for column in sa.inspect(conn).get_columns("alert_delivery_items")
        }
        assert {"span_from", "span_to", "anomalous_buckets", "episodes"} <= item_columns

        with Operations.context(MigrationContext.configure(conn)):
            _migration().downgrade()
        pending_columns = {
            column["name"] for column in sa.inspect(conn).get_columns("alert_pending_items")
        }
        assert pending_columns == {"id", "bucket", "actual_count", "expected_count"}
        item_columns = {
            column["name"] for column in sa.inspect(conn).get_columns("alert_delivery_items")
        }
        assert item_columns == {"id"}
