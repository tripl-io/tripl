"""What one ``collect_metrics`` run stores and reports, against a fake warehouse.

The task body, the cardinality analysis and the event generator are the real
ones; only the adapter and the collection window are replaced.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.base import ColumnInfo, FieldContractExpectation, FieldContractViolation
from tripl.core.adapters.registry import set_adapter_factory
from tripl.core.bucketing import to_utc
from tripl.models.distribution_drift import DistributionDrift
from tripl.models.event_field_observation import EventFieldObservation
from tripl.models.event_metric import EventMetric
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.scan_config import ScanConfig
from tripl.tests._metrics_world import _create_scan_config
from tripl.worker.db import set_worker_session_factory
from tripl.worker.tasks.metrics import tasks as metrics

# Midnight, so a warehouse may also hand the bucket back as a plain ``date``.
_BUCKET = datetime(2026, 1, 1, tzinfo=UTC)
_HOUR = timedelta(hours=1)
_COLUMNS = ["screen", "action", "app_version"]


def _spellings(instant: datetime) -> list[date]:
    """One bucket as different drivers decode it."""
    spelled: list[date] = [
        instant.replace(tzinfo=None),
        instant.astimezone(timezone(timedelta(hours=9))),
    ]
    if instant.hour == 0:
        spelled.append(instant.date())
    return spelled


class _Warehouse:
    """``facts`` are ``(bucket, (screen, action, app_version), count)``."""

    def __init__(
        self,
        facts: list[tuple[datetime, tuple[str, str, str], int]],
        *,
        contracts: str = "clean",
        mixed_buckets: bool = False,
    ) -> None:
        self._facts = facts
        self._contracts = contracts
        self._mixed_buckets = mixed_buckets
        self._skipped: list[FieldContractExpectation] = []

    def test_connection(self) -> bool:
        return True

    def get_columns(self, base_query: str) -> list[ColumnInfo]:
        return [ColumnInfo("time", "DateTime"), *(ColumnInfo(name, "String") for name in _COLUMNS)]

    def _rows(
        self, time_from: datetime, time_to: datetime
    ) -> Iterator[tuple[date, tuple[str, str, str], int]]:
        for bucket, cells, count in self._facts:
            if time_from <= bucket < time_to:
                for spelled in _spellings(bucket) if self._mixed_buckets else [bucket]:
                    yield spelled, cells, count

    def get_full_breakdown(
        self, base_query: str, regular_columns: list[str], *_args: object, **_kwargs: object
    ) -> tuple[list[str], list[str], list[str], list[tuple[object, ...]]]:
        return regular_columns, [], [], [(*cells, count) for _, cells, count in self._facts]

    def get_time_bucketed_counts(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        regular_columns: list[str],
        json_columns: list[str],
        json_value_paths: dict[str, list[str]] | None,
        time_from: datetime,
        time_to: datetime,
        limit: int = 100000,
    ) -> tuple[list[str], list[str], list[tuple[object, ...]]]:
        rows = [(bucket, *cells, count) for bucket, cells, count in self._rows(time_from, time_to)]
        return regular_columns, [], rows

    def get_time_bucketed_breakdown_counts_multi(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        breakdown_columns: list[str],
        regular_columns: list[str],
        json_columns: list[str],
        json_value_paths: dict[str, list[str]] | None,
        time_from: datetime,
        time_to: datetime,
        values_limit: int | None = None,
        limit: int = 100000,
    ) -> tuple[list[str], list[str], list[tuple[object, ...]]]:
        rows = [
            (bucket, column, cells[_COLUMNS.index(column)], False, *cells, count)
            for bucket, cells, count in self._rows(time_from, time_to)
            for column in breakdown_columns
        ]
        return regular_columns, [], rows

    def validate_field_contracts(
        self, base_query: str, expectations: list[FieldContractExpectation], **_kwargs: object
    ) -> list[FieldContractViolation]:
        if self._contracts == "raises":
            raise RuntimeError("engine said no")
        if self._contracts == "skips":
            self._skipped.extend(expectations)
        return []

    def take_skipped_field_contracts(self) -> list[FieldContractExpectation]:
        taken, self._skipped = self._skipped, []
        return taken

    def close(self) -> None:
        return None


def _add_fields(
    session: Session, event_type_id: uuid.UUID, *, contract_regex: str | None = None
) -> None:
    """``screen``, which carries the contract if there is one, and ``action``."""
    for name, regex in (("screen", contract_regex), ("action", None)):
        session.add(
            FieldDefinition(
                id=uuid.uuid4(),
                event_type_id=event_type_id,
                name=name,
                display_name=name.title(),
                field_type="string",
                contract_regex=regex,
            )
        )


def _collect(
    monkeypatch: pytest.MonkeyPatch,
    factory: sessionmaker[Session],
    config: ScanConfig,
    warehouse: _Warehouse,
) -> dict[str, object]:
    set_worker_session_factory(factory)
    set_adapter_factory(lambda ds: warehouse)
    monkeypatch.setattr(
        metrics,
        "_resolve_collection_window",
        lambda *args, **kwargs: (_BUCKET, _BUCKET + _HOUR, False),
    )
    return metrics.collect_metrics.run(str(config.id))


@pytest.mark.parametrize("grouped", [False, True], ids=["single-type", "grouped"])
@pytest.mark.parametrize(
    ("contracts", "failed_per_type", "skipped_per_type"),
    [("clean", 0, 0), ("raises", 1, 0), ("skips", 0, 1)],
)
def test_the_summary_counts_contracts_that_were_not_checked(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    contracts: str,
    failed_per_type: int,
    skipped_per_type: int,
    grouped: bool,
) -> None:
    """A check that raised and an expectation the engine declined, summed over types."""
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=not grouped)
        config.event_name_format = "{screen}"
        if grouped:
            config.event_type_column = "action"
            for name in ("tap", "swipe"):
                event_type = EventType(
                    id=uuid.uuid4(),
                    project_id=config.project_id,
                    name=name,
                    display_name=name,
                    description="",
                )
                session.add(event_type)
                session.flush()
                _add_fields(session, event_type.id, contract_regex="^map")
        else:
            assert config.event_type_id is not None
            _add_fields(session, config.event_type_id, contract_regex="^map")
        session.commit()

    result = _collect(
        monkeypatch,
        sync_session_factory,
        config,
        _Warehouse(
            [(_BUCKET, ("map", "tap", "1.0"), 5), (_BUCKET, ("map", "swipe", "1.0"), 3)],
            contracts=contracts,
        ),
    )

    checked_types = 2 if grouped else 1
    assert result["contract_checks_failed"] == failed_per_type * checked_types
    assert result["contract_expectations_skipped"] == skipped_per_type * checked_types


def test_every_bucketed_table_stores_one_utc_instant_whatever_the_driver_decoded(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same bucket decoded naive, zoned and as a date lands in one row, summed."""
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.event_type_id is not None
        config.event_name_format = "{action}"
        config.metric_breakdown_columns = ["screen"]
        config.app_version_column = "app_version"
        config.distribution_drift_fields = ["screen"]
        config.baseline_window_buckets = 1
        config.min_history_buckets = 1
        _add_fields(session, config.event_type_id)
        session.commit()

    cells = ("map", "tap", "1.0")
    _collect(
        monkeypatch,
        sync_session_factory,
        config,
        _Warehouse([(_BUCKET - _HOUR, cells, 7), (_BUCKET, cells, 5)], mixed_buckets=True),
    )

    total = 5 * len(_spellings(_BUCKET))
    with sync_session_factory() as session:
        volumes = session.execute(select(EventMetric)).scalars().all()
        breakdowns = session.execute(select(EventMetricBreakdown)).scalars().all()
        drifts = session.execute(select(DistributionDrift)).scalars().all()

    # One row per scope: the event and its type, and for drift the scan and the type.
    assert [(to_utc(row.bucket), row.count) for row in volumes] == [(_BUCKET, total)] * 2
    assert sorted(row.breakdown_column for row in breakdowns) == [
        "app_version",
        "app_version",
        "screen",
        "screen",
    ]
    assert {(to_utc(row.bucket), row.count) for row in breakdowns} == {(_BUCKET, total)}
    assert [(to_utc(row.bucket), row.current_total) for row in drifts] == [(_BUCKET, total)] * 2


@pytest.mark.parametrize(("lookback_hours", "observed"), [(24, [("screen", 2, 100)]), (None, [])])
def test_only_a_declared_lookback_records_the_values_seen_per_field(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    lookback_hours: int | None,
    observed: list[tuple[str, int, int]],
) -> None:
    """The fallback window is one tick wide, too narrow to replace a full scan's values."""
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.event_type_id is not None
        config.event_name_format = "{action}"
        config.scan_lookback_hours = lookback_hours
        _add_fields(session, config.event_type_id)
        session.commit()

    _collect(
        monkeypatch,
        sync_session_factory,
        config,
        _Warehouse([(_BUCKET, ("map", "tap", "1.0"), 62), (_BUCKET, ("spot", "tap", "1.0"), 38)]),
    )

    with sync_session_factory() as session:
        rows = session.execute(
            select(
                FieldDefinition.name,
                EventFieldObservation.distinct_count,
                EventFieldObservation.total_count,
            ).join(FieldDefinition, FieldDefinition.id == EventFieldObservation.field_definition_id)
        ).all()
    assert [tuple(row) for row in rows] == observed
