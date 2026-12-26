"""Which metrics a fact table's shape is holding up, and the sentence that says so.

There is exactly ONE definition of "this metric would break if that fact table
changed" and it lives here. The pattern is ``services/scans/scan_config_lookup`` for a
different entity: that module exists because three doors could delete a
``FieldDefinition`` and strand a scan's event-name format, so it holds one
predicate plus one message builder and every door calls both.

The doors here are ``fact_table_service.update_fact_table`` (renaming or dropping
a named row filter, dropping or renaming an introspected COLUMN a metric
aggregates or filters on, and unbinding the data source) and
``fact_table_service.delete_fact_table``. All four edits leave a metric pointing
at something that no longer exists, and the reference is stored by NAME or by id
inside opaque JSON — nothing repoints it. The failure is not raised at edit time
today: it surfaces later, in a worker task, as
``core.metrics.fact_conditions._resolve_named_filter_fragment``'s "row filter
{name!r} is not defined on fact table {id}", as that module's ``allowed_columns``
rejection of a measure / breakdown / condition column, or as ``metric_collect``'s
"FactTable {id} has no data source bound", against a metric the user did not
touch.

Every predicate here is scoped to ONE fact table id, because the names it matches
are only meaningful against the table that defines them: two tables routinely
carry a filter or a column of the same name, and a cross-table ratio metric reads
both. An unscoped union would refuse an edit to one table by citing a reference
that lives on the other — a refusal the operator cannot act on, because the
metric it names is not doing anything wrong.

Why 409 rather than cascading the rename: a ratio metric stores its operands'
``fact_table_id`` and ``row_filters`` as plain JSON inside ANOTHER metric's
``config`` column, so a cascade would be a cross-entity write into untyped data —
exactly the option ``scan_config_lookup`` declined for the same reason. The save
path already answers this question the same way, with a 422 from
``metric_definition_service._verify_fact_metric``; the user learns the same fact
either way.

Status is deliberately NOT filtered. ``metric_definition_service``'s
``_fact_collection_group`` keeps only ``active`` metrics because it is choosing
what to collect NOW; a referential guard is about the stored graph, and a paused
metric hits the identical error the moment it is reactivated.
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

# How many metric names one conflict sentence spells out before it summarises the
# rest. NOTHING bounds how many metric definitions a project may hold: creation
# checks only that the name is unique in the project, and the model's only
# constraint is ``uq_metric_def_project_name``. (``_LIST_HARD_CAP`` is not that
# bound — it clamps the ``LIMIT`` of ``list_metric_definitions``, a page size on a
# different query.) ``metrics_depending_on`` selects the project's fact metrics
# with no limit and hands the whole list to the sentence, so without this cap one
# PATCH produces an error body that grows with the project — a name is up to 255
# characters. Ten is enough to recognise what is in the way; the count that
# follows is enough to know how much more there is.
_MAX_NAMED_METRICS = 10


def metric_operands(
    metric: MetricDefinition,
) -> list[tuple[str | None, uuid.UUID | None, Mapping[str, object]]]:
    """``(role, fact table id, config)`` of everything a stored fact metric reads.

    The metric's own scope comes first, with no role: the single operand, or a
    ratio's numerator repeated as a column. The ratio operands stored in
    ``config`` follow. An id that is missing or does not parse is ``None``
    rather than an error: the worker reports a corrupt row, and one must not turn
    an edit or a collection of something else into a 500.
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
    """Every fact metric in the project that reads this fact table, any status.

    One query for the project's fact metrics, then the membership test in Python:
    a ratio metric's operand ids live in the ``config`` JSON, which is not
    indexable, so there is no narrower SQL predicate to push down. Bounded by the
    project's metric count, and this runs only on the mutating paths.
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
    """The config scopes of ``metric`` whose names resolve against ``fact_table_id``.

    ``fact_table_id=None`` means "do not scope" and returns every scope.

    A scope is EXCLUDED only when it positively names a different table. An
    operand carrying no id, or an unparseable one, stays included: a scope whose
    table cannot be determined has to remain guarded, or one corrupt row quietly
    becomes an unprotected one.

    The top-level scope is the single-operand config, so it is matched against
    the metric's own ``fact_table_id`` — which for a ratio is the numerator's
    table (see ``models/metric_definition``: "the single operand, or the ratio
    numerator").
    """
    return [
        scope
        for _role, table_id, scope in metric_operands(metric)
        if fact_table_id is None or table_id in (None, fact_table_id)
    ]


def metric_named_filters(
    metric: MetricDefinition, *, fact_table_id: uuid.UUID | None = None
) -> set[str]:
    """Every stored row-filter NAME this metric resolves on ``fact_table_id``.

    Reads ``row_filters`` from the single-operand config and from both ratio
    operands.

    ``fact_table_id`` narrows the answer to the operands that actually read that
    table; pass ``None`` for the unscoped question — every name this metric
    resolves anywhere — which is what a caller wants only when it is not deciding
    whether ONE table's edit is safe.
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
    """Every COLUMN of ``fact_table_id`` this metric names at collection time.

    The operand scopes contribute ``measure_column``, ``distinct_column`` and
    every ``conditions[].column`` — the same three the save path checks in
    ``metric_definition_service._verify_fact_operand`` and the worker rechecks
    against ``allowed_columns``.

    The breakdown dimensions live on the metric ROW rather than in ``config``
    (``metric_collect._metric_breakdown_columns`` reads exactly these three) and
    carry no operand of their own. Attributing them to every table this metric
    reads is not an approximation: a ratio whose operands sit on DIFFERENT tables
    is refused breakdowns outright at save time by
    ``metric_definition_service._reject_cross_table_ratio_breakdowns``, so a
    metric that has any reads one table on both sides.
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
    """The 409 body every fact-table door shares, with three clauses differing.

    ``lead`` is a complete sentence naming the refused action; ``reason`` is a
    clause the count completes — "<reason> 2 metrics: …" — and ``then`` completes
    "…, then <then>." Everything between is identical on purpose: an operator who
    hits this on a filter rename and again on Delete must read one rule, not three
    similar-sounding ones.

    ``reason`` is PASSIVE ("This fact table is read by") rather than active ("read
    it") so the one sentence stays grammatical at both counts; with an active verb
    the singular case reads "1 metric read it".

    It names the metrics, states that nothing repoints the reference, and names
    the one edit that unblocks the change.
    """
    listed = list(metrics[:_MAX_NAMED_METRICS])
    named = "; ".join(f"'{metric.name}'" for metric in listed)
    remaining = len(metrics) - len(listed)
    if remaining > 0:
        named = f"{named} and {remaining} more"
    one = len(metrics) == 1
    counted = f"{len(metrics)} metric" if one else f"{len(metrics)} metrics"
    # The back-references have to agree with the count, or the plural case reads
    # "2 metrics reference it: 'A'; 'B'. ... so THAT METRIC'S collection fails" —
    # a sentence that names two metrics and then instructs the reader about one.
    # Same defect "(s)" had, moved one clause along (see the identical note in
    # scan_config_lookup.name_format_conflict_detail).
    subject = "that metric's collection fails" if one else "those metrics' collections fail"
    instruction = "Edit the metric" if one else "Edit those metrics"
    return (
        f"{lead} {reason} {counted}: {named}. "
        f"Nothing repoints that reference, so {subject} on the next run. "
        f"{instruction} first, then {then}."
    )
