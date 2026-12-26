from __future__ import annotations

import logging
import math
import uuid
from collections.abc import Collection, Sequence
from datetime import datetime, timedelta
from functools import partial
from typing import Any, Literal, cast

from sqlalchemy import ColumnElement, and_, case
from sqlalchemy.orm import Session

from tripl.core.adapters.base import BaseAdapter
from tripl.core.analyzers._event_generator_merge import format_value
from tripl.core.analyzers.distribution_drift import TopShift, compute_psi
from tripl.core.analyzers.event_generator import GenerationResult
from tripl.core.analyzers.event_plan import RowNaming, name_row
from tripl.core.bucketing import stored_bucket, to_utc
from tripl.core.bulk_rows import Excluded, delete_keys, upsert
from tripl.core.json_string_columns import scan_source_query
from tripl.core.scan_naming import group_column_index
from tripl.json_paths import (
    MAX_PROPERTY_FIELDS,
    group_json_value_paths,
    is_property_field,
    split_property_field,
)
from tripl.models.distribution_drift import DistributionDrift
from tripl.models.domain_enums import DistributionDriftBand
from tripl.models.event import Event
from tripl.models.event_metric import EventMetric
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.event_type import EventType
from tripl.models.metric_value import MetricValue
from tripl.models.metric_value_breakdown import MetricValueBreakdown
from tripl.models.scan_config import ScanConfig
from tripl.models.shadow_event_candidate import SHADOW_STATUS_NEW, ShadowEventCandidate
from tripl.worker.tasks.metrics._helpers import MAX_BREAKDOWN_VALUE_LENGTH

logger = logging.getLogger(__name__)

# The column that scopes an event-metric row: one event, or its type's rollup.
type ScopeColumn = Literal["event_id", "event_type_id"]


class _EventNameMemo:
    """Memoize ``event_plan.name_row`` across a statement's rows by dimension cells.

    Keys on ``id(col_meta)`` plus each cell's type and text, without the count, which never
    affects the name. Raw values would merge equal cells that print differently (``1`` and
    ``True``, ``Decimal("1.0")`` and ``Decimal("1.00")``) and fail on lists and dicts.
    """

    def __init__(
        self,
        config: ScanConfig,
        *,
        reg_index: dict[str, int],
        json_index: dict[str, int],
        n_reg: int,
        json_value_names: list[str],
    ) -> None:
        self._naming = RowNaming(
            reg_index=reg_index,
            json_index=json_index,
            n_reg=n_reg,
            json_value_names=json_value_names,
            event_name_format=config.event_name_format,
            event_group_rules=config.event_group_rules,
            event_type_column=config.event_type_column,
            time_column=config.time_column,
        )
        self._names: dict[tuple[object, ...], str | None] = {}

    def __call__(
        self, data_row: Sequence[object], col_meta: dict[str, dict[str, object]]
    ) -> str | None:
        cells = data_row[:-1]
        key = (id(col_meta), tuple(map(type, cells)), tuple(map(str, cells)))
        if key in self._names:
            return self._names[key]
        named = name_row(data_row, col_meta, self._naming)
        name = self._names[key] = None if named is None else named.name
        return name


def _normalize_breakdown_value(value: object) -> str:
    formatted = format_value(value)
    if len(formatted) <= MAX_BREAKDOWN_VALUE_LENGTH:
        return formatted
    return formatted[:MAX_BREAKDOWN_VALUE_LENGTH]


def _is_supported_metric_breakdown_column(
    config: ScanConfig,
    *,
    column: str,
    regular_cols: list[str],
    json_cols: Sequence[str] = (),
) -> bool:
    """Return whether ``column`` can be collected as a breakdown of this scan's rows.

    Scalars must be in ``regular_cols`` (excluding event type and time columns);
    property entries (``<json_column>.<path>``) must target ``json_cols`` and
    match the path grammar (invalid legacy entries return ``False``).
    """
    if column in (config.event_type_column, config.time_column):
        return False
    try:
        prop = split_property_field(column)
    except ValueError:
        return False
    if prop is None:
        return column in regular_cols
    return prop[0] in json_cols


def _is_supported_configured_breakdown_column(
    config: ScanConfig,
    *,
    column: str,
    regular_cols: list[str],
    json_cols: Sequence[str] = (),
) -> bool:
    """Validate a user-configured ``metric_breakdown_columns`` entry.

    Excludes ``app_version_column`` (collected separately; duplicating it causes
    Postgres ``ON CONFLICT`` collisions and spurious ``Other`` rows). Allows
    ``platform_column``; keep the base test unchanged for app-version collection.
    """
    return (
        _is_supported_metric_breakdown_column(
            config,
            column=column,
            regular_cols=regular_cols,
            json_cols=json_cols,
        )
        and column != config.app_version_column
    )


def _is_supported_distribution_drift_field(
    config: ScanConfig,
    *,
    field_name: str,
    regular_cols: list[str],
    json_cols: Sequence[str] = (),
) -> bool:
    return _is_supported_metric_breakdown_column(
        config,
        column=field_name,
        regular_cols=regular_cols,
        json_cols=json_cols,
    )


def _within_property_cap(field: str, selected: Collection[str]) -> bool:
    """Return whether adding ``field`` stays within ``MAX_PROPERTY_FIELDS`` JSON properties.

    Enforces the cap across the union of scan- and event-level lists because
    each property parses JSON per row. Scalars and already-selected fields pass.
    """
    if not is_property_field(field) or field in selected:
        return True
    return sum(1 for item in selected if is_property_field(item)) < MAX_PROPERTY_FIELDS


def _serialize_distribution_top_movers(top_movers: list[TopShift]) -> list[dict[str, object]]:
    return [
        {
            "value": shift.value,
            "baseline_share": shift.baseline_share,
            "current_share": shift.current_share,
            "contribution": shift.contribution,
        }
        for shift in top_movers
    ]


def _get_scan_json_value_path_map(config: ScanConfig) -> dict[str, list[str]]:
    return group_json_value_paths(config.json_value_paths)


def _upsert_event_metrics_rows(
    session: Session, *, rows: list[dict[str, object]], scope_column: ScopeColumn
) -> None:
    upsert(
        session,
        EventMetric,
        rows,
        keys=["scan_config_id", scope_column, "bucket"],
        update=["count"],
        executemany=True,
    )


def _upsert_event_metric_breakdown_rows(
    session: Session, *, rows: list[dict[str, object]], scope_column: ScopeColumn
) -> None:
    upsert(
        session,
        EventMetricBreakdown,
        rows,
        keys=[
            "scan_config_id",
            scope_column,
            "bucket",
            "breakdown_column",
            "breakdown_value",
            "is_other",
        ],
        update=["count"],
        executemany=True,
    )


def _upsert_shadow_event_candidates(
    session: Session,
    *,
    rows: list[dict[str, object]],
    accumulate_names: Collection[str] = frozenset(),
) -> None:
    """Upsert shadow candidates, keeping user resolutions and newer windows intact.

    ``first_seen_at`` moves back only, ``last_seen_at`` forward, and ``status`` stays untouched.
    Windows at or past ``last_seen_at`` update ``sample_properties``, ``event_type_id`` (only
    while ``new``), and ``observed_count`` (adding for ``accumulate_names`` across chunks).
    """
    batches = (
        ([row for row in rows if row["event_name"] not in accumulate_names], False),
        ([row for row in rows if row["event_name"] in accumulate_names], True),
    )
    for batch, accumulate in batches:
        upsert(
            session,
            ShadowEventCandidate,
            batch,
            keys=["scan_config_id", "event_name"],
            update=partial(_shadow_conflict_set, accumulate=accumulate),
        )


def _shadow_conflict_set(
    excluded: Excluded,
    *,
    accumulate: bool,
) -> dict[str, ColumnElement[Any]]:
    """The ON CONFLICT assignments ``_upsert_shadow_event_candidates`` documents."""
    candidate = ShadowEventCandidate
    # The incoming window reaches at least as late as the stored one.
    newer = excluded.last_seen_at >= candidate.last_seen_at
    incoming_count = (
        candidate.observed_count + excluded.observed_count
        if accumulate
        else excluded.observed_count
    )
    return {
        "observed_count": case((newer, incoming_count), else_=candidate.observed_count),
        "event_type_id": case(
            (
                and_(candidate.status == SHADOW_STATUS_NEW, newer),
                excluded.event_type_id,
            ),
            else_=candidate.event_type_id,
        ),
        "sample_properties": case(
            (newer, excluded.sample_properties),
            else_=candidate.sample_properties,
        ),
        "first_seen_at": case(
            (excluded.first_seen_at < candidate.first_seen_at, excluded.first_seen_at),
            else_=candidate.first_seen_at,
        ),
        "last_seen_at": case((newer, excluded.last_seen_at), else_=candidate.last_seen_at),
    }


def _delete_distribution_drifts_rows(
    session: Session,
    *,
    scan_config_id: uuid.UUID,
    keys: Sequence[tuple[uuid.UUID | None, datetime, str]],
) -> int:
    """Delete produced drift rows for a replayed chunk.

    Splits NULL ``event_type_id`` (scan-wide) keys out with explicit ``IS NULL``
    because tuple ``IN`` comparisons containing NULL evaluate to unknown.
    """
    scoped_keys = [key for key in keys if key[0] is not None]
    scan_wide_keys = [
        (bucket, field_name)
        for (event_type_id, bucket, field_name) in keys
        if event_type_id is None
    ]

    in_config = DistributionDrift.scan_config_id == scan_config_id
    return delete_keys(
        session,
        DistributionDrift,
        [DistributionDrift.event_type_id, DistributionDrift.bucket, DistributionDrift.field_name],
        scoped_keys,
        in_config,
    ) + delete_keys(
        session,
        DistributionDrift,
        [DistributionDrift.bucket, DistributionDrift.field_name],
        scan_wide_keys,
        in_config,
        DistributionDrift.event_type_id.is_(None),
    )


def _collect_metric_breakdown_rows(  # noqa: C901
    *,
    adapter: BaseAdapter,
    config: ScanConfig,
    interval_code: str,
    regular_cols: list[str],
    json_cols: list[str],
    json_value_path_map: dict[str, list[str]],
    time_from: datetime,
    time_to: datetime,
    query_row_limit: int,
    reg_index: dict[str, int],
    json_index: dict[str, int],
    n_reg: int,
    gen_results: dict[str, GenerationResult],
    single_result: GenerationResult | None,
    et_by_name: dict[str, EventType],
    event_names: _EventNameMemo | None = None,
) -> tuple[list[dict[str, object]], list[dict[str, object]], bool]:
    event_agg: dict[tuple[uuid.UUID, uuid.UUID, datetime, str, str, bool], int] = {}
    type_agg: dict[tuple[uuid.UUID, uuid.UUID, datetime, str, str, bool], int] = {}
    et_col_idx = group_column_index(config, reg_index)

    breakdown_columns: list[str] = []
    scan_breakdown_column_set: set[str] = set()
    event_breakdown_columns_by_event_id: dict[uuid.UUID, set[str]] = {}
    seen_breakdown_columns: set[str] = set()
    unsupported_breakdown_columns: set[str] = set()

    def add_supported_column(
        configured_column: str, *, source: str, allow_reserved_roles: bool = False
    ) -> bool:
        # ``allow_reserved_roles`` is for the columns this function adds itself
        # because the scan designates them (the platform column), not for the
        # ones a user typed into a metric_breakdown_columns list.
        is_supported = (
            _is_supported_metric_breakdown_column
            if allow_reserved_roles
            else _is_supported_configured_breakdown_column
        )
        if is_supported(
            config,
            column=configured_column,
            regular_cols=regular_cols,
            json_cols=json_cols,
        ) and _within_property_cap(configured_column, seen_breakdown_columns):
            if configured_column not in seen_breakdown_columns:
                breakdown_columns.append(configured_column)
                seen_breakdown_columns.add(configured_column)
            return True
        if configured_column not in unsupported_breakdown_columns:
            logger.warning(
                "Skipping unsupported metric breakdown column %r for scan %s (%s)",
                configured_column,
                config.id,
                source,
            )
            unsupported_breakdown_columns.add(configured_column)
        return False

    for configured_column in config.metric_breakdown_columns or []:
        if configured_column in scan_breakdown_column_set:
            continue
        if add_supported_column(configured_column, source="scan_config"):
            scan_breakdown_column_set.add(configured_column)

    # The designated platform column is collected as a scan-level breakdown so
    # platform values land in EventMetricBreakdown — powering the per-event
    # platform presence matrix and per-platform volume anomalies — without the
    # user also listing it in metric_breakdown_columns. Deduped against the set
    # above so it is never queried twice.
    if (
        config.platform_column
        and config.platform_column not in scan_breakdown_column_set
        and add_supported_column(
            config.platform_column,
            source="platform_column",
            allow_reserved_roles=True,
        )
    ):
        scan_breakdown_column_set.add(config.platform_column)

    generation_results: list[GenerationResult] = []
    if single_result is not None:
        generation_results.append(single_result)
    generation_results.extend(gen_results.values())
    for generation_result in generation_results:
        for event in generation_result.events_by_name.values():
            event_columns: set[str] = set()
            for configured_column in event.metric_breakdown_columns or []:
                if add_supported_column(configured_column, source=f"event:{event.id}"):
                    event_columns.add(configured_column)
            if event_columns:
                event_breakdown_columns_by_event_id[event.id] = event_columns

    if not breakdown_columns:
        return [], [], False

    (
        _col_names,
        breakdown_json_value_names,
        rows,
    ) = adapter.get_time_bucketed_breakdown_counts_multi(
        scan_source_query(adapter, config),
        config.time_column or "",
        interval_code,
        breakdown_columns,
        regular_cols,
        json_cols,
        json_value_path_map,
        time_from,
        time_to,
        values_limit=config.metric_breakdown_values_limit,
        limit=query_row_limit + 1,
    )
    truncated = len(rows) > query_row_limit
    rows = rows[:query_row_limit]
    logger.info(
        "Got %s bucketed breakdown rows for %s from ClickHouse",
        len(rows),
        ", ".join(breakdown_columns),
    )

    event_name_of = event_names or _EventNameMemo(
        config,
        reg_index=reg_index,
        json_index=json_index,
        n_reg=n_reg,
        json_value_names=breakdown_json_value_names,
    )
    for row in rows:
        bucket = stored_bucket(row[0])
        breakdown_column = str(row[1])
        breakdown_value = _normalize_breakdown_value(row[2])
        is_other = bool(row[3])
        data_row = row[4:]
        cnt = int(cast(int | str | float, row[-1]))
        col_meta: dict[str, dict[str, object]]
        events_by_name: dict[str, Event]
        event_type_id: uuid.UUID | None

        if et_col_idx is not None:
            et_name = str(data_row[et_col_idx])
            event_type = et_by_name.get(et_name)
            if event_type is None:
                continue
            event_type_id = event_type.id
            gen_result: GenerationResult | None = gen_results.get(et_name)
            if gen_result is None:
                continue
            col_meta = gen_result.col_meta
            events_by_name = gen_result.events_by_name
        else:
            event_type_id = config.event_type_id
            if single_result is None:
                continue
            col_meta = single_result.col_meta
            events_by_name = single_result.events_by_name

        event_name = event_name_of(data_row, col_meta)

        scan_wide_column = breakdown_column in scan_breakdown_column_set

        if event_name:
            ev = events_by_name.get(event_name)
            event_columns = (
                event_breakdown_columns_by_event_id.get(ev.id, set())
                if isinstance(ev, Event)
                else set()
            )
            if isinstance(ev, Event) and (scan_wide_column or breakdown_column in event_columns):
                key = (
                    config.id,
                    ev.id,
                    bucket,
                    breakdown_column,
                    breakdown_value,
                    is_other,
                )
                event_agg[key] = event_agg.get(key, 0) + cnt

        if event_type_id and scan_wide_column:
            key = (
                config.id,
                event_type_id,
                bucket,
                breakdown_column,
                breakdown_value,
                is_other,
            )
            type_agg[key] = type_agg.get(key, 0) + cnt

    event_rows: list[dict[str, object]] = [
        {
            "id": uuid.uuid4(),
            "scan_config_id": sc_id,
            "event_id": ev_id,
            "event_type_id": None,
            "bucket": bucket,
            "breakdown_column": column,
            "breakdown_value": value,
            "is_other": is_other,
            "count": total,
        }
        for (sc_id, ev_id, bucket, column, value, is_other), total in event_agg.items()
    ]
    type_rows: list[dict[str, object]] = [
        {
            "id": uuid.uuid4(),
            "scan_config_id": sc_id,
            "event_id": None,
            "event_type_id": et_id,
            "bucket": bucket,
            "breakdown_column": column,
            "breakdown_value": value,
            "is_other": is_other,
            "count": total,
        }
        for (sc_id, et_id, bucket, column, value, is_other), total in type_agg.items()
    ]
    return event_rows, type_rows, truncated


def _collect_app_version_breakdown_rows(
    *,
    config: ScanConfig,
    regular_cols: list[str],
    rows: list[tuple[object, ...]],
    json_value_names: list[str],
    reg_index: dict[str, int],
    json_index: dict[str, int],
    n_reg: int,
    gen_results: dict[str, GenerationResult],
    single_result: GenerationResult | None,
    et_by_name: dict[str, EventType],
    event_names: _EventNameMemo | None = None,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Derive app-version breakdowns from primary ``get_time_bucketed_counts`` rows.

    Primary rows already group by every regular column (including
    ``app_version_column``), avoiding a second warehouse scan. Reuses ``event_names``.
    """
    version_column = config.app_version_column
    if not version_column:
        return [], []
    if not _is_supported_metric_breakdown_column(
        config,
        column=version_column,
        regular_cols=regular_cols,
    ):
        logger.warning(
            "Skipping unsupported app_version_column %r for scan %s",
            version_column,
            config.id,
        )
        return [], []

    version_idx = reg_index.get(version_column)
    if version_idx is None:
        logger.warning(
            "Skipping app_version_column %r for scan %s: column missing from metric rows",
            version_column,
            config.id,
        )
        return [], []

    et_col_idx = group_column_index(config, reg_index)
    event_counts: dict[tuple[uuid.UUID, uuid.UUID, datetime, str], int] = {}
    type_counts: dict[tuple[uuid.UUID, uuid.UUID, datetime, str], int] = {}

    event_name_of = event_names or _EventNameMemo(
        config,
        reg_index=reg_index,
        json_index=json_index,
        n_reg=n_reg,
        json_value_names=json_value_names,
    )
    for row in rows:
        bucket = stored_bucket(row[0])
        data_row = row[1:]
        if version_idx >= len(data_row) - 1:
            continue
        version_value = _normalize_breakdown_value(data_row[version_idx])
        cnt = int(cast(int | str | float, row[-1]))
        col_meta: dict[str, dict[str, object]]
        events_by_name: dict[str, Event]
        event_type_id: uuid.UUID | None

        if et_col_idx is not None:
            et_name = str(data_row[et_col_idx])
            event_type = et_by_name.get(et_name)
            if event_type is None:
                continue
            event_type_id = event_type.id
            gen_result: GenerationResult | None = gen_results.get(et_name)
            if gen_result is None:
                continue
            col_meta = gen_result.col_meta
            events_by_name = gen_result.events_by_name
        else:
            event_type_id = config.event_type_id
            if single_result is None:
                continue
            col_meta = single_result.col_meta
            events_by_name = single_result.events_by_name

        event_name = event_name_of(data_row, col_meta)

        if event_name:
            ev = events_by_name.get(event_name)
            if isinstance(ev, Event):
                event_key = (config.id, ev.id, bucket, version_value)
                event_counts[event_key] = event_counts.get(event_key, 0) + cnt

        if event_type_id:
            type_key = (config.id, event_type_id, bucket, version_value)
            type_counts[type_key] = type_counts.get(type_key, 0) + cnt

    event_rows, type_rows = _build_app_version_breakdown_rows(
        version_column=version_column,
        event_counts=event_counts,
        type_counts=type_counts,
    )
    return event_rows, type_rows


def _build_app_version_breakdown_rows(
    *,
    version_column: str,
    event_counts: dict[tuple[uuid.UUID, uuid.UUID, datetime, str], int],
    type_counts: dict[tuple[uuid.UUID, uuid.UUID, datetime, str], int],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Persist one ``is_other=False`` breakdown row per ``(scope, bucket, version)``.

    Stores every distinct version verbatim; SemVer latest-N retention and
    "Other" rollup happen at read time (``metrics_service.get_app_version_series``)
    so timelines do not depend on chunk boundaries.
    """
    event_rows: list[dict[str, object]] = [
        {
            "id": uuid.uuid4(),
            "scan_config_id": sc_id,
            "event_id": ev_id,
            "event_type_id": None,
            "bucket": bucket,
            "breakdown_column": version_column,
            "breakdown_value": version,
            "is_other": False,
            "count": total,
        }
        for (sc_id, ev_id, bucket, version), total in event_counts.items()
    ]
    type_rows: list[dict[str, object]] = [
        {
            "id": uuid.uuid4(),
            "scan_config_id": sc_id,
            "event_id": None,
            "event_type_id": et_id,
            "bucket": bucket,
            "breakdown_column": version_column,
            "breakdown_value": version,
            "is_other": False,
            "count": total,
        }
        for (sc_id, et_id, bucket, version), total in type_counts.items()
    ]
    return event_rows, type_rows


def _collect_distribution_drift_rows(
    *,
    adapter: BaseAdapter,
    config: ScanConfig,
    interval_code: str,
    interval_delta: timedelta,
    regular_cols: list[str],
    json_cols: list[str],
    json_value_path_map: dict[str, list[str]],
    time_from: datetime,
    time_to: datetime,
    query_row_limit: int,
    reg_index: dict[str, int],
    et_by_name: dict[str, EventType],
) -> tuple[list[dict[str, object]], int, bool]:
    distribution_fields: list[str] = []
    seen_fields: set[str] = set()
    for configured_field in config.distribution_drift_fields or []:
        if configured_field in seen_fields:
            continue
        seen_fields.add(configured_field)
        if _is_supported_distribution_drift_field(
            config,
            field_name=configured_field,
            regular_cols=regular_cols,
            json_cols=json_cols,
        ) and _within_property_cap(configured_field, distribution_fields):
            distribution_fields.append(configured_field)
            continue
        logger.warning(
            "Skipping unsupported distribution drift field %r for scan %s",
            configured_field,
            config.id,
        )

    if not distribution_fields:
        return [], 0, False

    baseline_window_buckets = max(int(config.baseline_window_buckets or 1), 1)
    min_history_buckets = max(int(config.min_history_buckets or 1), 1)
    history_from = time_from - interval_delta * baseline_window_buckets

    _col_names, _json_value_names, rows = adapter.get_time_bucketed_breakdown_counts_multi(
        scan_source_query(adapter, config),
        config.time_column or "",
        interval_code,
        distribution_fields,
        regular_cols,
        json_cols,
        json_value_path_map,
        history_from,
        time_to,
        values_limit=None,
        limit=query_row_limit + 1,
    )
    truncated = len(rows) > query_row_limit
    rows = rows[:query_row_limit]
    logger.info(
        "Got %s bucketed distribution drift rows for %s from warehouse",
        len(rows),
        ", ".join(distribution_fields),
    )

    # Buckets below are ``stored_bucket`` values, aware UTC, so
    # the window they are compared against is stamped the same way. Only the
    # comparison bounds: the adapter above gets the window exactly as the caller
    # passed it, like every other collector query.
    window_from = to_utc(time_from)
    window_to = to_utc(time_to)

    # Pre-group by ``(event_type_id, field_name)`` then ``bucket`` so baseline
    # lookups walk only predecessor keys instead of rescanning a flat dict up
    # to ``metrics_row_limit`` rows.
    grouped: dict[tuple[uuid.UUID | None, str], dict[datetime, dict[str, int]]] = {}
    et_col_idx = group_column_index(config, reg_index)

    def add_count(
        *,
        event_type_id: uuid.UUID | None,
        field_name: str,
        bucket: datetime,
        value: str,
        count: int,
    ) -> None:
        by_bucket = grouped.setdefault((event_type_id, field_name), {})
        bucket_counts = by_bucket.setdefault(bucket, {})
        bucket_counts[value] = bucket_counts.get(value, 0) + count

    for row in rows:
        bucket = stored_bucket(row[0])
        field_name = str(row[1])
        field_value = _normalize_breakdown_value(row[2])
        data_row = row[4:]
        count = int(cast(int | str | float, row[-1]))

        event_type_id: uuid.UUID | None = None
        if et_col_idx is not None:
            event_type_name = str(data_row[et_col_idx])
            event_type = et_by_name.get(event_type_name)
            if event_type is not None:
                event_type_id = event_type.id
        else:
            event_type_id = config.event_type_id

        add_count(
            event_type_id=None,
            field_name=field_name,
            bucket=bucket,
            value=field_value,
            count=count,
        )
        if event_type_id is not None:
            add_count(
                event_type_id=event_type_id,
                field_name=field_name,
                bucket=bucket,
                value=field_value,
                count=count,
            )

    output_rows: list[dict[str, object]] = []
    significant_count = 0
    scopes = sorted(grouped, key=lambda item: (str(item[0] or ""), item[1]))
    for event_type_id, field_name in scopes:
        by_bucket = grouped[(event_type_id, field_name)]
        ordered_buckets = sorted(by_bucket)
        for index, bucket in enumerate(ordered_buckets):
            if bucket < window_from or bucket >= window_to:
                continue

            baseline_from = bucket - interval_delta * baseline_window_buckets
            baseline_counts: dict[str, int] = {}
            # Count distinct populated buckets (not rows or values) against
            # ``min_history_buckets``.
            baseline_bucket_count = 0
            # Walk ``ordered_buckets[:index]`` backwards over half-open
            # ``[baseline_from, bucket)`` and stop once below ``baseline_from``.
            for prior_bucket in reversed(ordered_buckets[:index]):
                if prior_bucket < baseline_from:
                    break
                baseline_bucket_count += 1
                for value, count in by_bucket[prior_bucket].items():
                    baseline_counts[value] = baseline_counts.get(value, 0) + count

            # A live reference into ``grouped``, not a copy: ``compute_psi`` takes
            # a Mapping and only reads it. Keep it that way.
            current_counts = by_bucket[bucket]

            if baseline_bucket_count < min_history_buckets or not current_counts:
                continue

            result = compute_psi(baseline_counts, current_counts)
            top_movers = _serialize_distribution_top_movers(result.top_movers)
            if result.band == DistributionDriftBand.significant.value:
                significant_count += 1
            output_rows.append(
                {
                    "id": uuid.uuid4(),
                    "scan_config_id": config.id,
                    "event_type_id": event_type_id,
                    "field_name": field_name,
                    "bucket": bucket,
                    "psi": result.psi,
                    "band": result.band,
                    "baseline_total": result.baseline_total,
                    "current_total": result.current_total,
                    "top_movers": top_movers,
                }
            )

    return output_rows, significant_count, truncated


def _drop_non_finite_values(rows: list[dict[str, object]], *, kind: str) -> list[dict[str, object]]:
    """Drop rows whose ``value`` is NaN or ±infinity and log the count.

    Dropped (not zeroed) after the window delete so non-finite warehouse results
    leave the bucket absent instead of poisoning downstream stats or drawing a
    false drop.
    """
    finite = [row for row in rows if _is_finite_value(row.get("value"))]
    dropped = len(rows) - len(finite)
    if dropped:
        logger.warning("Dropped %d non-finite %s row(s) before upsert", dropped, kind)
    return finite


def _is_finite_value(value: object) -> bool:
    """Return ``False`` only for NaN or ±infinity numbers.

    Passes non-numeric values (``str``, ``None``, ``bool``) through as ``True``
    so the DB raises the real type error instead of silently dropping the row.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        # Not a number at all: leave it to the DB, which owns that error.
        return True
    return math.isfinite(value)


def _upsert_metric_values_rows(
    session: Session,
    *,
    rows: list[dict[str, object]],
) -> int:
    """Upsert ``MetricValue`` rows on ``(definition, config, bucket)``, updating ``value``.

    Drops non-finite rows first (:func:`_drop_non_finite_values`) and returns
    the count actually written. Splits NULL ``scan_config_id`` catalog rows onto
    their partial unique index.
    """
    rows = _drop_non_finite_values(rows, kind="metric value")
    # Catalog rows carry a NULL scan_config_id, which a UNIQUE constraint treats
    # as distinct, so they conflict on their own partial unique index.
    upsert(
        session,
        MetricValue,
        [row for row in rows if row["scan_config_id"] is None],
        keys=["metric_definition_id", "bucket"],
        update=["value"],
        index_where=MetricValue.scan_config_id.is_(None),
    )
    upsert(
        session,
        MetricValue,
        [row for row in rows if row["scan_config_id"] is not None],
        keys=["metric_definition_id", "scan_config_id", "bucket"],
        update=["value"],
    )
    return len(rows)


def _upsert_metric_value_breakdown_rows(
    session: Session,
    *,
    rows: list[dict[str, object]],
) -> int:
    """Upsert catalog (NULL ``scan_config_id``) ``MetricValueBreakdown`` rows.

    Updates ``value`` on conflict on the partial unique index, drops non-finite
    rows first (:func:`_drop_non_finite_values`), and returns rows written.
    """
    rows = _drop_non_finite_values(rows, kind="metric breakdown")
    upsert(
        session,
        MetricValueBreakdown,
        rows,
        keys=[
            "metric_definition_id",
            "bucket",
            "breakdown_column",
            "breakdown_value",
            "is_other",
        ],
        update=["value"],
        index_where=MetricValueBreakdown.scan_config_id.is_(None),
    )
    return len(rows)
