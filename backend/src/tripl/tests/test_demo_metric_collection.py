"""Worker-integration tests: the REAL metric collectors over the demo's in-memory engine.

Like ``test_metric_collection.py`` this uses the sync SQLite database and patches
``_resolve_value_window``; the adapter factory returns the real
``DemoMemoryAdapter`` (no fakes, no network), and the metric definitions are
built through the authoritative ``*Create`` schemas + ``to_create_values()``.

It covers the four collector kinds, per-dimension breakdowns, fact-metric
batching, window idempotency, the unsupported-query error path, and the anomaly
detect path.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from _pytest.monkeypatch import MonkeyPatch
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.demo_memory import DemoMemoryAdapter
from tripl.core.adapters.registry import set_adapter_factory
from tripl.core.analyzers.anomaly_detector import (
    AnomalyDetectionSettings,
    SeriesPoint,
    detect_anomalies,
)
from tripl.core.demo_warehouse.schema import ACTIVE_SESSIONS_SQL
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricStatus,
    ScanInterval,
)
from tripl.models.event_metric import EventMetric
from tripl.models.fact_table import FactTable
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.metric_value_breakdown import MetricValueBreakdown
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.schemas.fact_table import (
    FactTableColumnSchema,
    FactTableCreate,
    FactTableRowFilter,
)
from tripl.schemas.metric_definition import (
    EventCompositionMetricCreate,
    FactMetricCreate,
    FactOperand,
    SqlConfig,
    SqlMetricCreate,
)
from tripl.tests._catalog_seed import add_event
from tripl.tests._sqlite import add_parents_first
from tripl.worker.db import set_worker_session_factory
from tripl.worker.tasks.metrics import detect, metric_collect

# Fixed clock, so the engine generates the same rows every run.
ANCHOR = datetime(2026, 3, 2, tzinfo=UTC)
# Twelve days: enough history for the detector, few enough rows to generate.
_WINDOW = (ANCHOR - timedelta(days=12), ANCHOR)

# The demo monitoring builder's Wave-1 anomaly-detector settings.
_ANOMALY_SETTINGS = AnomalyDetectionSettings(
    baseline_window_buckets=14,
    min_history_buckets=7,
    sigma_threshold=3.0,
    min_expected_count=10,
)

_ORDERS_SQL = "SELECT created_at, amount, currency, user_id, country, status FROM orders"


# ── adapters ─────────────────────────────────────────────────────────────────


def _make_adapter() -> DemoMemoryAdapter:
    """The demo engine at a clock that aligns with ``_WINDOW``."""
    return DemoMemoryAdapter(now=ANCHOR)


class _CountingAdapter(DemoMemoryAdapter):
    """Counts its shared multi-aggregate scans, to prove the batch runs ONE."""

    def __init__(self) -> None:
        super().__init__(now=ANCHOR)
        self.multi_aggregate_calls = 0

    def get_time_bucketed_multi_aggregate(self, *args: object, **kwargs: object):  # type: ignore[override]
        self.multi_aggregate_calls += 1
        return super().get_time_bucketed_multi_aggregate(*args, **kwargs)  # type: ignore[arg-type]


def _patch_collectors(
    monkeypatch: MonkeyPatch,
    factory: sessionmaker[Session],
    adapter: DemoMemoryAdapter,
) -> None:
    set_worker_session_factory(factory)
    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(metric_collect, "_resolve_value_window", lambda *a, **k: _WINDOW)


# ── demo-parity seeding (same *Create schemas as the catalog builder) ─────────


@dataclass(frozen=True)
class _Seeded:
    project_id: uuid.UUID
    data_source_id: uuid.UUID
    fact_table_id: uuid.UUID
    scan_config_id: uuid.UUID
    numerator_event_id: uuid.UUID
    denominator_event_id: uuid.UUID
    metric_ids: dict[str, uuid.UUID]


def _seed_demo(session: Session) -> _Seeded:
    project = Project(
        id=uuid.uuid4(),
        name="Demo Metrics",
        slug=f"demo-{uuid.uuid4().hex[:8]}",
        description="",
    )
    data_source = DataSource(
        id=uuid.uuid4(),
        project_id=project.id,
        name=f"Demo DS {uuid.uuid4().hex[:8]}",
        db_type="demo",
        host="demo",
        port=0,
        database_name="demo",
        username="",
        password_encrypted="",
    )
    add_parents_first(session, [project, data_source])
    session.commit()

    # The source scan grid the event_composition metric's values are keyed to.
    scan_config = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=data_source.id,
        project_id=project.id,
        name="Demo scan",
        base_query="SELECT * FROM events",
        time_column="event_time",
        cardinality_threshold=100,
        interval="1h",
    )
    session.add(scan_config)
    session.commit()

    fact_table = _seed_orders_fact_table(session, project.id, data_source.id)

    numerator_event_id = add_event(session, project.id).id
    denominator_event_id = add_event(session, project.id).id
    _seed_conversion_event_metrics(session, scan_config, numerator_event_id, denominator_event_id)

    metric_ids = _seed_metric_definitions(
        session,
        project_id=project.id,
        data_source_id=data_source.id,
        fact_table_id=fact_table.id,
        numerator_event_id=numerator_event_id,
        denominator_event_id=denominator_event_id,
    )
    return _Seeded(
        project_id=project.id,
        data_source_id=data_source.id,
        fact_table_id=fact_table.id,
        scan_config_id=scan_config.id,
        numerator_event_id=numerator_event_id,
        denominator_event_id=denominator_event_id,
        metric_ids=metric_ids,
    )


def _seed_orders_fact_table(
    session: Session, project_id: uuid.UUID, data_source_id: uuid.UUID
) -> FactTable:
    create = FactTableCreate(
        name="orders",
        display_name="Orders",
        description="One row per store order, used by the revenue fact metrics.",
        color="#0ea5e9",
        data_source_id=data_source_id,
        sql=_ORDERS_SQL,
        timestamp_column="created_at",
        columns=[
            FactTableColumnSchema(name="created_at", type="timestamp"),
            FactTableColumnSchema(name="amount", type="number"),
            FactTableColumnSchema(name="currency", type="string"),
            FactTableColumnSchema(name="user_id", type="string"),
            FactTableColumnSchema(name="country", type="string"),
            FactTableColumnSchema(name="status", type="string"),
        ],
        identifier_columns=["user_id"],
        row_filters=[FactTableRowFilter(name="completed", sql="status = 'completed'")],
    )
    fact_table = FactTable(project_id=project_id, order=0, **create.to_create_values())
    session.add(fact_table)
    session.commit()
    return fact_table


def _seed_conversion_event_metrics(
    session: Session,
    scan_config: ScanConfig,
    numerator_event_id: uuid.UUID,
    denominator_event_id: uuid.UUID,
) -> None:
    """Seed numerator/denominator event counts so the ratio reads as a fraction."""
    base = ANCHOR - timedelta(days=2)
    for hour in range(24):
        bucket = base + timedelta(hours=hour)
        session.add(
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=scan_config.id,
                event_id=numerator_event_id,
                event_type_id=None,
                bucket=bucket,
                count=8 + hour % 5,
            )
        )
        session.add(
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=scan_config.id,
                event_id=denominator_event_id,
                event_type_id=None,
                bucket=bucket,
                count=100 + hour * 3,
            )
        )
    session.commit()


def _seed_metric_definitions(
    session: Session,
    *,
    project_id: uuid.UUID,
    data_source_id: uuid.UUID,
    fact_table_id: uuid.UUID,
    numerator_event_id: uuid.UUID,
    denominator_event_id: uuid.UUID,
) -> dict[str, uuid.UUID]:
    """The four demo catalog metrics, built through the same *Create schemas."""
    sql_metric = SqlMetricCreate(
        name="active_sessions",
        display_name="Active Sessions",
        description="Distinct sessions seen per day.",
        color="#6366f1",
        order=0,
        unit="sessions",
        status=MetricStatus.active,
        anomaly_detection_enabled=True,
        config=SqlConfig(metric_sql=ACTIVE_SESSIONS_SQL, time_column="ts"),
        data_source_id=data_source_id,
        interval=ScanInterval.d1,
    )
    conversion_metric = EventCompositionMetricCreate(
        name="purchase_conversion",
        display_name="Purchase conversion",
        description="Completed purchases per Home Screen View.",
        color="#22c55e",
        order=1,
        unit="%",
        status=MetricStatus.active,
        anomaly_detection_enabled=True,
        composition=MetricComposition.ratio,
        numerator_event_id=numerator_event_id,
        denominator_event_id=denominator_event_id,
    )
    revenue_metric = FactMetricCreate(
        name="revenue_completed",
        display_name="Revenue (completed)",
        description="Sum of completed-order amounts per day.",
        color="#f59e0b",
        order=2,
        unit="$",
        status=MetricStatus.active,
        anomaly_detection_enabled=True,
        composition=MetricComposition.single,
        interval=ScanInterval.d1,
        fact_table_id=fact_table_id,
        aggregation=MetricAggregation.sum,
        measure_column="amount",
        row_filters=["completed"],
    )
    aov_metric = FactMetricCreate(
        name="average_order_value",
        display_name="Average order value",
        description="Completed-order revenue divided by completed-order count.",
        color="#a855f7",
        order=3,
        unit="$",
        status=MetricStatus.active,
        anomaly_detection_enabled=True,
        composition=MetricComposition.ratio,
        interval=ScanInterval.d1,
        numerator=FactOperand(
            fact_table_id=fact_table_id,
            aggregation=MetricAggregation.sum,
            measure_column="amount",
        ),
        denominator=FactOperand(
            fact_table_id=fact_table_id,
            aggregation=MetricAggregation.count,
        ),
    )

    metric_ids: dict[str, uuid.UUID] = {}
    for create in (sql_metric, conversion_metric, revenue_metric, aov_metric):
        definition = MetricDefinition(project_id=project_id, **create.to_create_values())
        session.add(definition)
        session.flush()
        metric_ids[create.name] = definition.id
    session.commit()
    return metric_ids


def _metric_values(session: Session, metric_id: uuid.UUID) -> list[MetricValue]:
    return list(
        session.execute(select(MetricValue).where(MetricValue.metric_definition_id == metric_id))
        .scalars()
        .all()
    )


# ── each collector kind runs over the demo engine ────────────────────────


def test_collect_each_kind_over_the_demo_engine(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """All four demo metric kinds collect real values from the engine."""
    with sync_session_factory() as session:
        seeded = _seed_demo(session)

    _patch_collectors(monkeypatch, sync_session_factory, _make_adapter())

    for name in ("active_sessions", "purchase_conversion"):
        result = metric_collect.collect_metric_definitions.run(
            str(seeded.metric_ids[name]), force=True
        )
        assert result.get("skipped") is None, name
    facts = [str(seeded.metric_ids[n]) for n in ("revenue_completed", "average_order_value")]
    assert metric_collect.collect_fact_metrics_batch.run(facts, force=True)["errors"] == 0

    with sync_session_factory() as session:
        # sql: distinct sessions per day -- positive integer-ish counts.
        sessions_rows = _metric_values(session, seeded.metric_ids["active_sessions"])
        assert sessions_rows, "sql metric produced no values"
        assert all(row.value > 0 for row in sessions_rows)
        assert all(row.scan_config_id is None for row in sessions_rows)

        # fact single: daily order revenue -- positive dollar sums.
        revenue_rows = _metric_values(session, seeded.metric_ids["revenue_completed"])
        assert revenue_rows, "fact single produced no values"
        assert all(row.value > 0 for row in revenue_rows)
        assert all(row.scan_config_id is None for row in revenue_rows)

        # fact ratio: average order value -- within the generated amount range.
        aov_rows = _metric_values(session, seeded.metric_ids["average_order_value"])
        assert aov_rows, "fact ratio produced no values"
        assert all(0.0 < row.value <= 60.0 for row in aov_rows), [row.value for row in aov_rows]

        # event_composition ratio: a fraction, keyed by the source scan grid.
        conversion_rows = _metric_values(session, seeded.metric_ids["purchase_conversion"])
        assert conversion_rows, "event_composition produced no values"
        assert all(0.0 < row.value < 1.0 for row in conversion_rows)
        assert all(row.scan_config_id == seeded.scan_config_id for row in conversion_rows)

        # Every kind stamped a successful collection lifecycle.
        for name in seeded.metric_ids:
            definition = session.get(MetricDefinition, seeded.metric_ids[name])
            assert definition is not None
            assert definition.last_collection_status == "success", name
            assert definition.last_collected_at is not None, name


# ── per-dimension breakdown from the real collector ───────────────────────────


def test_fact_metric_breakdown_over_the_demo_engine(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """A breakdown-configured fact metric writes real per-country breakdown rows."""
    with sync_session_factory() as session:
        seeded = _seed_demo(session)
        # A revenue-by-country fact metric (same shape as revenue, plus a
        # country breakdown) built via the demo's FactMetricCreate schema.
        create = FactMetricCreate(
            name="revenue_by_country",
            display_name="Revenue by country",
            description="Daily order revenue, broken down by country.",
            color="#0ea5e9",
            order=4,
            unit="$",
            status=MetricStatus.active,
            composition=MetricComposition.single,
            interval=ScanInterval.d1,
            fact_table_id=seeded.fact_table_id,
            aggregation=MetricAggregation.sum,
            measure_column="amount",
        )
        definition = MetricDefinition(project_id=seeded.project_id, **create.to_create_values())
        definition.breakdown_columns = ["country"]
        definition.breakdown_values_limit = 3
        session.add(definition)
        session.commit()
        breakdown_metric_id = definition.id

    _patch_collectors(monkeypatch, sync_session_factory, _make_adapter())

    result = metric_collect.collect_fact_metrics_batch.run([str(breakdown_metric_id)], force=True)
    assert result["values"] > 0
    assert result["breakdown_values"] > 0

    with sync_session_factory() as session:
        rows = list(
            session.execute(
                select(MetricValueBreakdown).where(
                    MetricValueBreakdown.metric_definition_id == breakdown_metric_id
                )
            )
            .scalars()
            .all()
        )
        assert rows, "no breakdown rows written"
        assert all(row.breakdown_column == "country" for row in rows)
        assert all(row.value > 0 for row in rows)
        # The generated countries (top-N + an 'Other' rollup).
        values = {row.breakdown_value for row in rows}
        assert values & {"US", "GB", "Other"}


# ── fact-metric batching shares one scan over the demo engine ────────────


def test_fact_metric_batching_shares_one_scan(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """collect_fact_metrics_batch groups compatible fact metrics into ONE scan."""
    with sync_session_factory() as session:
        seeded = _seed_demo(session)

    adapter = _CountingAdapter()
    _patch_collectors(monkeypatch, sync_session_factory, adapter)

    result = metric_collect.collect_fact_metrics_batch.run(
        [
            str(seeded.metric_ids["revenue_completed"]),
            str(seeded.metric_ids["average_order_value"]),
        ],
        force=True,
    )

    assert result["metrics"] == 2
    assert result["collected"] == 2
    assert result["errors"] == 0
    assert result["values"] > 0
    # Both fact metrics share the ``orders`` fact table + interval, so the batch
    # runs exactly ONE multi-aggregate scan (the completed-filter spec, the AOV
    # sum spec and the AOV count spec all ride one query).
    assert adapter.multi_aggregate_calls == 1

    with sync_session_factory() as session:
        for name in ("revenue_completed", "average_order_value"):
            metric_id = seeded.metric_ids[name]
            rows = _metric_values(session, metric_id)
            assert rows, f"{name} produced no batched values"
            assert all(row.scan_config_id is None for row in rows)
            definition = session.get(MetricDefinition, metric_id)
            assert definition is not None
            assert definition.last_collection_status == "success", name


def test_batched_collection_is_idempotent_on_rerun(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """Collecting the same window twice replaces rows, never duplicates them."""
    with sync_session_factory() as session:
        seeded = _seed_demo(session)

    metric_ids = [
        str(seeded.metric_ids["revenue_completed"]),
        str(seeded.metric_ids["average_order_value"]),
    ]

    _patch_collectors(monkeypatch, sync_session_factory, _make_adapter())
    metric_collect.collect_fact_metrics_batch.run(metric_ids, force=True)
    with sync_session_factory() as session:
        first_count = len(_metric_values(session, seeded.metric_ids["revenue_completed"]))
        first_values = {
            (row.bucket, row.value)
            for row in _metric_values(session, seeded.metric_ids["revenue_completed"])
        }

    # Re-run the SAME window with a fresh adapter (same clock -> same data).
    _patch_collectors(monkeypatch, sync_session_factory, _make_adapter())
    metric_collect.collect_fact_metrics_batch.run(metric_ids, force=True)
    with sync_session_factory() as session:
        second_values = {
            (row.bucket, row.value)
            for row in _metric_values(session, seeded.metric_ids["revenue_completed"])
        }

    assert first_count > 0
    assert second_values == first_values, "window-delete-then-upsert must not duplicate rows"


# ── unsupported SQL is an honest error, never a fabricated success ────────────


def test_unsupported_sql_metric_records_error(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """A SQL shape the engine can't compute records an error, no values."""
    with sync_session_factory() as session:
        seeded = _seed_demo(session)
        # An aggregate the engine does not recognise (only the seeded
        # distinct-sessions shape + plain scans are supported): it raises a
        # capability error rather than fabricating a series.
        create = SqlMetricCreate(
            name="unsupported_sql",
            display_name="Unsupported SQL",
            description="A daily amount sum the engine cannot compute.",
            color="#ef4444",
            order=5,
            unit="$",
            status=MetricStatus.active,
            config=SqlConfig(
                metric_sql=(
                    "SELECT toStartOfDay(event_time) AS ts, sum(amount) AS value FROM events"
                ),
                time_column="ts",
            ),
            data_source_id=seeded.data_source_id,
            interval=ScanInterval.d1,
        )
        definition = MetricDefinition(project_id=seeded.project_id, **create.to_create_values())
        session.add(definition)
        session.commit()
        unsupported_id = definition.id

    _patch_collectors(monkeypatch, sync_session_factory, _make_adapter())

    # The collector stamps the error and re-raises (the scheduler treats a raised
    # task as a failure); the persisted status/error is what the UI surfaces.
    with pytest.raises(Exception):  # noqa: B017 - WarehouseCapabilityError re-raised
        metric_collect.collect_metric_definitions.run(str(unsupported_id), force=True)

    with sync_session_factory() as session:
        definition = session.get(MetricDefinition, unsupported_id)
        assert definition is not None
        assert definition.last_collection_status == "error"
        assert definition.last_collection_error, "expected a user-facing error message"
        # No fabricated values were written.
        assert _metric_values(session, unsupported_id) == []


# ── the anomaly detect path runs over the real collected series ───────────────


def test_metric_anomaly_detect_path_over_collected_series(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """The real detector runs over the collected series and flags a clear spike."""
    with sync_session_factory() as session:
        seeded = _seed_demo(session)

    _patch_collectors(monkeypatch, sync_session_factory, _make_adapter())
    metric_collect.collect_metric_definitions.run(
        str(seeded.metric_ids["active_sessions"]), force=True
    )

    with sync_session_factory() as session:
        points = detect._load_metric_value_points(
            session,
            metric_definition_id=seeded.metric_ids["active_sessions"],
            history_from=ANCHOR - timedelta(days=40),
            time_to=ANCHOR + timedelta(days=1),
        )

    assert len(points) >= 10, "expected a real multi-day collected series"
    spike_bucket = points[-1].bucket

    # The detect path runs over the REAL collected series (no injected spike).
    baseline = detect_anomalies(
        points,
        interval=timedelta(days=1),
        evaluation_start=spike_bucket,
        evaluation_end=spike_bucket + timedelta(days=1),
        settings=_ANOMALY_SETTINGS,
        fill_gaps=True,
    ).anomalies
    assert isinstance(baseline, list)

    # An unmistakable spike on the newest bucket is flagged by the real detector,
    # proving a metric-scope anomaly is produced over the collected-shape series.
    peak = max(point.count for point in points)
    spiked = [SeriesPoint(bucket=point.bucket, count=point.count) for point in points[:-1]]
    spiked.append(SeriesPoint(bucket=spike_bucket, count=peak * 50))
    detected = detect_anomalies(
        spiked,
        interval=timedelta(days=1),
        evaluation_start=spike_bucket,
        evaluation_end=spike_bucket + timedelta(days=1),
        settings=_ANOMALY_SETTINGS,
        fill_gaps=True,
    ).anomalies
    assert any(anomaly.bucket == spike_bucket for anomaly in detected), "spike not flagged"
