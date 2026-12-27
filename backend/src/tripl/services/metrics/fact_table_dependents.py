"""Fact-table dependency checks and 409 conflict messages.

Used by ``fact_table_service.update_fact_table`` (filter rename/drop, column
drop/rename, data-source unbind) and ``delete_fact_table``. Metric definitions
store fact-table references inside JSON and nothing cascades renames, so edits
that would break collection are rejected with 409.

Every predicate scopes to one ``fact_table_id`` so cross-table ratio metrics do
not block edits on the unrelated table. Includes metrics of all statuses
(unlike ``_fact_collection_group``) because reactivating a paused metric hits
the same broken reference.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.domain_enums import MetricKind
from tripl.models.metric_definition import MetricDefinition

__all__ = [
    "fact_table_conflict_detail",
    "metric_fact_table_ids",
    "metric_named_filters",
    "metric_operands",
    "metric_used_columns",
    "metrics_depending_on",
    "metrics_needing_column",
    "metrics_needing_filter",
]

# Cap named metrics in a 409 message because project metric count is unbounded;
# remaining dependents are summarized by count.
_MAX_NAMED_METRICS = 10


def metric_operands(
    metric: MetricDefinition,
) -> list[tuple[str | None, uuid.UUID | None, Mapping[str, object]]]:
    """Return ``(role, fact_table_id, config)`` for every operand of ``metric``.

    Starts with ``(None, metric.fact_table_id, config)`` (single operand or
    ratio numerator), followed by ``numerator`` and ``denominator`` configs.
    Missing or unparseable ids yield ``None`` so a corrupt row never 500s edits.
    """
    config = metric.config if isinstance(metric.config, Mapping) else {}
    operands: list[tuple[str | None, uuid.UUID | None, Mapping[str, object]]] = [
        (None, metric.fact_table_id, config)
    ]
    for role in ("numerator", "denominator"):
        operand = config.get(role)
        if isinstance(operand, Mapping):
            try:
                table_id = uuid.UUID(str(operand.get("fact_table_id")))
            except ValueError:
                table_id = None
            operands.append((role, table_id, operand))
    return operands


def metric_fact_table_ids(metric: MetricDefinition) -> set[uuid.UUID]:
    """Every fact table read by one fact metric, including both ratio operands."""
    if MetricKind(metric.kind) is not MetricKind.fact:
        return set()
    return {table_id for _role, table_id, _scope in metric_operands(metric) if table_id is not None}


async def metrics_depending_on(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    fact_table_id: uuid.UUID,
) -> list[MetricDefinition]:
    """Return every fact metric in ``project_id`` (any status) reading ``fact_table_id``.

    Filters in Python because ratio operand ids live inside unindexed JSON.
    """
    candidates = (
        (
            await session.execute(
                select(MetricDefinition).where(
                    MetricDefinition.project_id == project_id,
                    MetricDefinition.kind == MetricKind.fact,
                )
            )
        )
        .scalars()
        .all()
    )
    return [metric for metric in candidates if fact_table_id in metric_fact_table_ids(metric)]


def _scopes_reading(
    metric: MetricDefinition, fact_table_id: uuid.UUID | None
) -> list[Mapping[str, object]]:
    """Return config scopes of ``metric`` resolving against ``fact_table_id``.

    ``None`` returns all scopes. Excludes a scope only when it names another
    table; missing or unparseable ids stay included so corrupt rows remain
    guarded. Top-level scope matches ``metric.fact_table_id`` (ratio numerator).
    """
    return [
        scope
        for _role, table_id, scope in metric_operands(metric)
        if fact_table_id is None or table_id in (None, fact_table_id)
    ]


def metric_named_filters(
    metric: MetricDefinition, *, fact_table_id: uuid.UUID | None = None
) -> set[str]:
    """Return stored ``row_filters`` names resolved by ``metric`` on ``fact_table_id``.

    Reads top-level and ratio operand scopes; pass ``fact_table_id=None`` for
    all tables.
    """
    names: set[str] = set()
    for scope in _scopes_reading(metric, fact_table_id):
        raw_list = scope.get("row_filters")
        if isinstance(raw_list, Sequence) and not isinstance(raw_list, (str, bytes)):
            names.update(item for item in raw_list if isinstance(item, str) and item)
    return names


def metric_used_columns(
    metric: MetricDefinition, *, fact_table_id: uuid.UUID | None = None
) -> set[str]:
    """Return every column of ``fact_table_id`` that ``metric`` reads at collection.

    Collects ``measure_column``, ``distinct_column``, ``conditions[].column``,
    and row-level breakdowns (``breakdown_columns``, ``app_version_column``,
    ``platform_column``); cross-table ratios forbid breakdowns at save time.
    """
    scopes = _scopes_reading(metric, fact_table_id)
    names: set[str] = set()
    for scope in scopes:
        for key in ("measure_column", "distinct_column"):
            value = scope.get(key)
            if isinstance(value, str) and value:
                names.add(value)
        raw_conditions = scope.get("conditions")
        if isinstance(raw_conditions, Sequence) and not isinstance(raw_conditions, (str, bytes)):
            for condition in raw_conditions:
                if isinstance(condition, Mapping):
                    column = condition.get("column")
                    if isinstance(column, str) and column:
                        names.add(column)
    if scopes:
        names.update(
            item for item in (metric.breakdown_columns or []) if isinstance(item, str) and item
        )
        for extra in (metric.app_version_column, metric.platform_column):
            if isinstance(extra, str) and extra:
                names.add(extra)
    return names


def metrics_needing_filter(
    metrics: Sequence[MetricDefinition], name: str, *, fact_table_id: uuid.UUID
) -> list[MetricDefinition]:
    """The subset of ``metrics`` that would lose a filter if ``name`` disappeared.

    ``fact_table_id`` is required, not optional: the name is a key into ONE
    table's stored filters, and the caller is always asking about one table's
    pending edit.
    """
    return [
        metric
        for metric in metrics
        if name in metric_named_filters(metric, fact_table_id=fact_table_id)
    ]


def metrics_needing_column(
    metrics: Sequence[MetricDefinition], name: str, *, fact_table_id: uuid.UUID
) -> list[MetricDefinition]:
    """The subset of ``metrics`` that would lose a column if ``name`` disappeared."""
    return [
        metric
        for metric in metrics
        if name in metric_used_columns(metric, fact_table_id=fact_table_id)
    ]


def fact_table_conflict_detail(
    *,
    metrics: Sequence[MetricDefinition],
    lead: str,
    reason: str,
    then: str,
) -> str:
    """Format the shared 409 message for fact-table dependency conflicts.

    ``lead`` names the refused action, ``reason`` is a passive clause completed
    by the metric count (so singular and plural stay grammatical), and ``then``
    completes the recovery instruction.
    """
    listed = list(metrics[:_MAX_NAMED_METRICS])
    named = "; ".join(f"'{metric.name}'" for metric in listed)
    remaining = len(metrics) - len(listed)
    if remaining > 0:
        named = f"{named} and {remaining} more"
    one = len(metrics) == 1
    counted = f"{len(metrics)} metric" if one else f"{len(metrics)} metrics"
    # Keep singular and plural pronouns aligned with ``counted``.
    subject = "that metric's collection fails" if one else "those metrics' collections fail"
    instruction = "Edit the metric" if one else "Edit those metrics"
    return (
        f"{lead} {reason} {counted}: {named}. "
        f"Nothing repoints that reference, so {subject} on the next run. "
        f"{instruction} first, then {then}."
    )
