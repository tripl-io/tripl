"""Catalog-generation, replay-sampling, and window-chunking helpers.

These back the Phase 1 (event sync) and replay paths of ``collect_metrics``:
rebuilding generation results from the live catalog and the last scan's column
metadata, accumulating/merging replay variable samples, and splitting a
collection window into bounded sub-windows. They are pure with respect to the
warehouse — they only read/write Postgres via the passed-in session — so they
live here, keeping ``__init__`` focused on task orchestration.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import cast

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from tripl.core.adapters.base import ColumnInfo
from tripl.core.analyzers._event_generator_variables import (
    ContextFacts,
    VariableIndex,
    build_variable_index,
)
from tripl.core.analyzers._json_object_properties import is_object_property
from tripl.core.analyzers.cardinality import _is_json_type
from tripl.core.analyzers.event_generator import GenerationResult
from tripl.core.analyzers.event_plan import event_name_format_columns
from tripl.core.name_template import VARIABLE_TOKEN_PATTERN
from tripl.core.plan_scope import main_branch_id
from tripl.core.scan_naming import scan_group_column
from tripl.json_paths import format_json_path_value
from tripl.models.event import Event
from tripl.models.event_metric import EventMetric
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.models.variable import Variable
from tripl.models.variable_value import VariableValue, VariableValueKind
from tripl.worker.tasks.metrics.metric_rows import _get_scan_json_value_path_map

logger = logging.getLogger(__name__)

_VARIABLE_TEMPLATE_PATTERN = re.compile(r"\$\{[^}]+\}")
# One ``${token}`` grammar for the codebase (``core.name_template``); the
# non-capturing sibling above answers a different question and stays local.
_VARIABLE_NAME_PATTERN = VARIABLE_TOKEN_PATTERN
_JSON_PATH_PART_PATTERN = re.compile(r"\A[a-zA-Z_][a-zA-Z0-9_]*\Z")
# The key filter already restricts the candidate set to ``run_scan`` rows, so
# this bound exists only so a malformed or future-version payload at the head
# of that list cannot cost the caller a good snapshot sitting one row behind it.
_SNAPSHOT_JOB_SCAN_LIMIT = 5


def _field_template(values: list[str]) -> str | None:
    """Return the single variable template in ``values`` for high-cardinality replay fields.

    Reuses templates persisted by earlier cardinality analysis so no-format scans
    match literal rows to templated catalog events without re-analyzing cardinality.
    """
    templates = sorted({value for value in values if _VARIABLE_TEMPLATE_PATTERN.search(value)})
    return templates[0] if len(templates) == 1 else None


def _warehouse_token_candidates(token: str, variable_index: VariableIndex) -> list[str]:
    """Return candidate warehouse paths for ``${token}``, most authoritative first.

    Starts with ``token`` itself, then falls back to the resolved variable's
    ``source_name``, bindings, and display name because shortened variable names
    differ from their warehouse paths.
    """
    variable = variable_index.resolve(token)
    if variable is None:
        return [token]
    source_tokens = VariableIndex.source_tokens_of(variable)
    return [token, *(other for other in source_tokens if other != token)]


# Cap replay JSON paths per column: each path adds a SELECT extract and row cell
# across the replay window. Paths configured on the scan count toward the limit
# but are never dropped; only newly augmented paths are refused.
_MAX_REPLAY_JSON_PATHS_PER_COLUMN = 200


class _ReplayJsonPathMap:
    """Validate, deduplicate, and cap JSON paths added to replay's query map.

    Validation is required here because resolved ``bindings`` include
    user-editable text that is interpolated into adapter JSON-path expressions.
    """

    def __init__(self, base: dict[str, list[str]], *, json_columns: list[str]) -> None:
        self._json_columns = set(json_columns)
        self.paths = {column: list(values) for column, values in base.items()}
        self._seen = {column: set(values) for column, values in self.paths.items()}
        self.capped_columns: set[str] = set()

    def admit(self, token: str) -> bool:
        """Add ``column.path`` if admissible; True once the map carries it.

        A path that was already there also answers True, so a caller walking a
        variable's source tokens stops at the first one that lands instead of
        also admitting a stale binding's path for a variable already covered.
        """
        column, _, path = token.partition(".")
        if not path or column not in self._json_columns:
            return False
        if any(not _JSON_PATH_PART_PATTERN.match(part) for part in path.split(".")):
            return False

        seen = self._seen.setdefault(column, set())
        if path in seen:
            return True
        if len(seen) >= _MAX_REPLAY_JSON_PATHS_PER_COLUMN:
            self.capped_columns.add(column)
            return False
        seen.add(path)
        self.paths.setdefault(column, []).append(path)
        return True


def _augment_json_value_paths_for_replay_tokens(
    *,
    json_value_path_map: dict[str, list[str]],
    json_columns: list[str],
    replay_events: list[Event],
    variable_index: VariableIndex,
) -> dict[str, list[str]]:
    """Add JSON paths referenced by ``${token}`` templates to replay's path map.

    Resolves each token via ``_warehouse_token_candidates`` and admits only the
    first valid path per variable so replay samples JSON-bound variables without
    widening the query once per binding.
    """
    if not json_columns or not replay_events:
        return json_value_path_map

    path_map = _ReplayJsonPathMap(json_value_path_map, json_columns=json_columns)
    for event in replay_events:
        for field_value in event.field_values:
            for token in _VARIABLE_NAME_PATTERN.findall(field_value.value):
                variable = variable_index.resolve(token)
                if variable is not None and is_object_property(variable):
                    # Skip object properties: extracting one would make a whole
                    # object a grouping key per replay row. Their values come
                    # from the sampler's whole objects instead.
                    continue
                for candidate in _warehouse_token_candidates(token, variable_index):
                    if path_map.admit(candidate):
                        break

    for column in sorted(path_map.capped_columns):
        # Log when the cap is hit so missing sample values are distinguishable
        # from resolution failures.
        logger.warning(
            "Replay JSON path cap reached for column %r (%s paths); "
            "variables beyond it collect no sample values this run",
            column,
            _MAX_REPLAY_JSON_PATHS_PER_COLUMN,
        )
    return path_map.paths


def _extend_unique_values(existing: list[str], incoming: list[str]) -> list[str]:
    seen = set(existing)
    out = list(existing)
    for value in incoming:
        if value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out


def _build_variable_lookup(
    session: Session,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
) -> VariableIndex:
    """Build the replay ``VariableIndex`` (called by ``catalog_sync``).

    Resolves tokens across shortened display names, ``source_name``, and
    user-authored ``bindings``.
    """
    return build_variable_index(session, project_id=project_id, branch_id=branch_id)


def _row_value_for_variable(
    variable: Variable,
    *,
    data_row: tuple[object, ...],
    reg_index: dict[str, int],
    json_value_index: dict[str, int],
) -> tuple[str, str] | None:
    """Locate ``(source_token, value)`` for ``variable`` in ``data_row``.

    A regular column that is present ends the walk even when NULL (stored as ``""``): a stale
    binding must not answer for it. A NULL JSON extract falls through: it looks like an absent path.
    Others are formatted as in the JSON sampler, so that one value is not stored twice.
    """
    for token in VariableIndex.source_tokens_of(variable):
        reg_idx = reg_index.get(token)
        if reg_idx is not None and reg_idx < len(data_row):
            cell = data_row[reg_idx]
            return token, str(cell) if cell is not None else ""

        json_idx = json_value_index.get(token)
        if json_idx is not None and json_idx < len(data_row):
            cell = data_row[json_idx]
            if cell is not None:
                return token, format_json_path_value(cell)
    return None


def _accumulate_replay_variable_samples(
    accum: dict[tuple[uuid.UUID, uuid.UUID, uuid.UUID], dict[str, object]],
    *,
    event: Event,
    data_row: tuple[object, ...],
    reg_index: dict[str, int],
    n_reg: int,
    n_json: int,
    json_value_names: list[str],
    variable_index: VariableIndex,
) -> None:
    json_value_index = {name: n_reg + n_json + idx for idx, name in enumerate(json_value_names)}
    for field_value in event.field_values:
        tokens = _VARIABLE_NAME_PATTERN.findall(field_value.value)
        if not tokens:
            continue
        for token in tokens:
            # Two questions, two lookups: the index answers which variable this
            # token MEANS, the row walk answers where that variable LIVES.
            variable = variable_index.resolve(token)
            # Excluded variables freeze observed values without purging them;
            # skip sampling here (matching ``record_variable_contexts`` and
            # ``_unfilled_json_path_candidates``) so replay does not grow them.
            if variable is None or variable.excluded_from_scans:
                continue

            located = _row_value_for_variable(
                variable,
                data_row=data_row,
                reg_index=reg_index,
                json_value_index=json_value_index,
            )
            if located is None:
                continue
            source_token, raw_value = located

            key = (variable.id, event.id, field_value.field_definition_id)
            entry = accum.setdefault(
                key,
                {
                    "variable_id": variable.id,
                    "event_id": event.id,
                    "field_definition_id": field_value.field_definition_id,
                    # The warehouse address the value actually came from, not
                    # the token that led here — for a shortened variable those
                    # are different strings and only the former names a column.
                    "source_column": source_token,
                    "values": [],
                },
            )
            entry["values"] = _extend_unique_values(
                cast(list[str], entry["values"]),
                [raw_value],
            )


def _merge_replay_variable_samples(
    session: Session,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
    cardinality_threshold: int,
    accumulated: dict[tuple[uuid.UUID, uuid.UUID, uuid.UUID], dict[str, object]],
) -> set[tuple[uuid.UUID, uuid.UUID, uuid.UUID]]:
    """Write the sampled values and return the contexts the merge changed.

    A stored list cut to the sample leaves its full union in ``accumulated``, so
    a later merge of the same run still counts the values the cut dropped.
    """
    if not accumulated:
        return set()

    variable_ids = {cast(uuid.UUID, payload["variable_id"]) for payload in accumulated.values()}
    event_ids = {cast(uuid.UUID, payload["event_id"]) for payload in accumulated.values()}
    field_ids = {
        cast(uuid.UUID, payload["field_definition_id"]) for payload in accumulated.values()
    }

    existing_query = select(VariableValue).where(
        VariableValue.project_id == project_id,
        VariableValue.variable_id.in_(variable_ids),
        VariableValue.event_id.in_(event_ids),
        VariableValue.field_definition_id.in_(field_ids),
    )
    if branch_id is not None:
        existing_query = existing_query.where(VariableValue.branch_id == branch_id)
    existing = session.execute(existing_query).scalars().all()
    existing_by_key = {
        (row.variable_id, row.event_id, row.field_definition_id): row for row in existing
    }

    touched: set[tuple[uuid.UUID, uuid.UUID, uuid.UUID]] = set()
    for key, payload in accumulated.items():
        values = cast(list[str], payload["values"])
        if not values:
            continue

        current = existing_by_key.get(key)
        stored = None if current is None else ContextFacts.of_row(current)
        # The full union, before the fold cuts the stored list to the sample.
        payload["values"] = merged = _extend_unique_values(stored.values if stored else [], values)
        observed = ContextFacts(
            source_column=cast(str, payload["source_column"]),
            value_kind=VariableValueKind.low.value,
            observed_count=len(merged),
            values=merged,
        )
        folded = (stored or observed).fold(observed, cardinality_threshold=cardinality_threshold)
        if folded == stored:
            continue
        if current is None:
            current = VariableValue(
                id=uuid.uuid4(),
                project_id=project_id,
                variable_id=cast(uuid.UUID, payload["variable_id"]),
                event_id=cast(uuid.UUID, payload["event_id"]),
                field_definition_id=cast(uuid.UUID, payload["field_definition_id"]),
            )
            if branch_id is not None:
                current.branch_id = branch_id
            session.add(current)
        folded.write_to(current)
        touched.add(key)

    return touched


def _sampled_values_for_variable(
    variable: Variable,
    values_by_token: dict[str, list[str]],
) -> tuple[str, list[str]] | None:
    """Return ``(source_token, values)`` for the first token in ``values_by_token``.

    Walks ``VariableIndex.source_tokens_of`` in priority order (the JSON-sampler
    counterpart to ``_row_value_for_variable``).
    """
    for token in VariableIndex.source_tokens_of(variable):
        values = values_by_token.get(token)
        if values:
            return token, values
    return None


def _accumulate_replay_json_samples_from_events(
    accum: dict[tuple[uuid.UUID, uuid.UUID, uuid.UUID], dict[str, object]],
    *,
    events: list[Event],
    json_path_samples: dict[str, dict[str, list[object]]],
    variable_index: VariableIndex,
) -> None:
    """Attribute ``get_json_path_samples`` results to variables without re-querying.

    Resolves each ``${token}`` via ``variable_index`` to its ``column.path``
    warehouse address so shortened variable names match sampled paths.
    """
    if not json_path_samples:
        return

    values_by_token: dict[str, list[str]] = {}
    for column, path_samples in json_path_samples.items():
        for path, samples in path_samples.items():
            token = f"{column}.{path}"
            formatted = [format_json_path_value(sample) for sample in samples]
            if not formatted:
                continue
            values_by_token[token] = _extend_unique_values(
                values_by_token.get(token, []), formatted
            )

    if not values_by_token:
        return

    for event in events:
        for field_value in event.field_values:
            tokens = _VARIABLE_NAME_PATTERN.findall(field_value.value)
            if not tokens:
                continue
            for token in tokens:
                variable = variable_index.resolve(token)
                # Same flag the row-walk accumulator honours, for the same
                # reason: an excluded variable's values are frozen, not gone,
                # and the cheaper sampling route must not be the one that keeps
                # growing them.
                if variable is None or variable.excluded_from_scans:
                    continue
                sampled = _sampled_values_for_variable(variable, values_by_token)
                if sampled is None:
                    continue
                source_token, token_values = sampled
                key = (variable.id, event.id, field_value.field_definition_id)
                entry = accum.setdefault(
                    key,
                    {
                        "variable_id": variable.id,
                        "event_id": event.id,
                        "field_definition_id": field_value.field_definition_id,
                        "source_column": source_token,
                        "values": [],
                    },
                )
                entry["values"] = _extend_unique_values(
                    cast(list[str], entry["values"]),
                    token_values,
                )


@dataclass
class ReplayGenerationResult(GenerationResult):
    """The live catalog of one event type, plus other ways to name its rows.

    ``col_meta`` is tried first, then each fallback in order: the first name the catalog knows wins.
    ``produced_by_scan`` is False for a grouped type this scan is not known to produce. Its rows
    match, but its events may belong to other scans and must not shape replay queries or samples.
    """

    fallback_col_meta: list[dict[str, dict[str, object]]] = field(default_factory=list)
    produced_by_scan: bool = True


def groups_in_scan(
    results: dict[str, GenerationResult], *, seen: Collection[str] = ()
) -> dict[str, GenerationResult]:
    """The groups the scan is known to produce, then those just ``seen`` in its rows.

    Known groups come first so that they keep their breakdown columns under the
    property cap in every chunk, whatever else a chunk holds.
    """
    known = {
        name: result
        for name, result in results.items()
        if not isinstance(result, ReplayGenerationResult) or result.produced_by_scan
    }
    return known | {
        name: result for name, result in results.items() if name in seen and name not in known
    }


def _snapshot_col_meta(payload: object) -> dict[str, dict[str, object]]:
    """The column metadata one serialized generation result recorded."""
    col_meta = payload.get("col_meta") if isinstance(payload, dict) else None
    if not isinstance(col_meta, dict):
        return {}
    return {column: meta for column, meta in col_meta.items() if isinstance(meta, dict)}


def _load_generation_snapshot(
    session: Session,
    *,
    config: ScanConfig,
) -> dict[str, object]:
    """The newest manual scan's snapshot, or ``{}`` when no scan recorded one."""
    # Filter on ``generation_snapshot`` because only ``run_scan`` writes it.
    # Keep ``.as_string()``: ``result_summary`` is ``sa.JSON`` (not JSONB), and
    # bare subscript compiles to ``JSON_QUOTE(JSON_EXTRACT(...))`` on SQLite
    # where ``json_quote(NULL)`` is ``'null'`` (always non-null). ``.as_string()``
    # emits ``->>`` on Postgres and ``JSON_EXTRACT`` on SQLite; ``nullslast()``
    # avoids Postgres ``DESC NULLS FIRST``.
    summaries = (
        session.execute(
            select(ScanJob.result_summary)
            .where(
                ScanJob.scan_config_id == config.id,
                ScanJob.status == ScanJobStatus.completed.value,
                ScanJob.result_summary["generation_snapshot"].as_string().isnot(None),
            )
            .order_by(ScanJob.completed_at.desc().nullslast())
            .limit(_SNAPSHOT_JOB_SCAN_LIMIT)
        )
        .scalars()
        .all()
    )

    for summary in summaries:
        if not isinstance(summary, dict):
            continue
        candidate = summary.get("generation_snapshot")
        if not isinstance(candidate, dict):
            continue
        try:
            version = int(candidate.get("version") or 0)
        except ValueError, TypeError:
            continue
        if version == 1:
            return candidate
    return {}


def _load_existing_generation_result(
    session: Session,
    *,
    project_id: uuid.UUID,
    event_type_id: uuid.UUID,
    columns: list[ColumnInfo],
    config: ScanConfig,
    snapshot_col_meta: dict[str, dict[str, object]],
    produced_by_scan: bool = True,
) -> ReplayGenerationResult:
    field_definitions = {
        fd.name: fd
        for fd in session.execute(
            select(FieldDefinition).where(FieldDefinition.event_type_id == event_type_id)
        ).scalars()
    }
    events = (
        session.execute(
            select(Event)
            .options(selectinload(Event.field_values))
            .where(
                Event.project_id == project_id,
                Event.event_type_id == event_type_id,
            )
        )
        .scalars()
        .all()
    )
    values_by_field_id: dict[uuid.UUID, list[str]] = {}
    for event in events:
        for field_value in event.field_values:
            values_by_field_id.setdefault(field_value.field_definition_id, []).append(
                field_value.value
            )

    name_columns = event_name_format_columns(config.event_name_format)
    json_value_path_map = _get_scan_json_value_path_map(config)
    # Two readings of the catalog, because a column whose cardinality verdict
    # changed leaves both templated and literal events: the first prefers the
    # template, the second the literal.
    live_col_meta: dict[str, dict[str, object]] = {}
    literal_col_meta: dict[str, dict[str, object]] = {}

    # The default event name joins its segments in this order, and the scan's
    # breakdown puts JSON columns after the regular ones.
    for column in sorted(columns, key=lambda column: _is_json_type(column.type_name)):
        if column.name == config.event_type_column or column.name == config.time_column:
            continue
        fd = field_definitions.get(column.name)
        if fd is None:
            continue

        if _is_json_type(column.type_name):
            meta: dict[str, object] = {
                "is_json": True,
                "json_passthrough_paths": [
                    f"{column.name}.{path}" for path in json_value_path_map.get(column.name, [])
                ],
            }
            live_col_meta[column.name] = literal_col_meta[column.name] = meta
            continue

        low: dict[str, object] = {"is_json": False, "is_low": True}
        values = values_by_field_id.get(fd.id, [])
        template = None if column.name in name_columns else _field_template(values)
        live_col_meta[column.name] = (
            low if template is None else {"is_json": False, "is_low": False, "template": template}
        )
        has_literal = any(not _VARIABLE_TEMPLATE_PATTERN.search(value) for value in values)
        literal_col_meta[column.name] = low if has_literal else live_col_meta[column.name]

    col_meta = {
        column: snapshot_col_meta.get(column, meta) for column, meta in live_col_meta.items()
    }
    # Compared with their order, which the default event name follows.
    distinct = [col_meta]
    for candidate in (live_col_meta, literal_col_meta, snapshot_col_meta):
        if candidate and all(list(candidate.items()) != list(seen.items()) for seen in distinct):
            distinct.append(candidate)
    return ReplayGenerationResult(
        columns_analyzed=len(col_meta),
        col_meta=col_meta,
        fallback_col_meta=distinct[1:],
        produced_by_scan=produced_by_scan,
        # Key on the stable scan identity (source_name), not the editable display name, so
        # metrics still attach to events the user has renamed. Falls back to name for legacy
        # rows whose source_name has not been backfilled yet.
        # Exclude archived events so they are ignored during metrics collection,
        # but keep their identities so the collector can tell "put away" from
        # "never planned" and leave coverage alone.
        events_by_name={
            (event.source_name or event.name): event
            for event in events
            if event.status != "archived"
        },
        archived_identities={
            (event.source_name or event.name) for event in events if event.status == "archived"
        },
    )


def _load_existing_generation_results(
    session: Session,
    *,
    config: ScanConfig,
    columns: list[ColumnInfo],
) -> tuple[dict[str, GenerationResult], GenerationResult | None]:
    """Build replay-time event matching metadata without warehouse cardinality scans.

    Events always come from the live catalog. The last manual scan contributes
    only its column metadata, which the catalog cannot always give back: a field
    whose events hold two different templates has no single one to derive.
    """
    snapshot = _load_generation_snapshot(session, config=config)
    if scan_group_column(config) is not None:
        # Scope to the main branch (matching ``tasks.main_plan_event_types_by_name``):
        # working branches deep-copy event types under identical names, so an
        # unscoped dict lets branch copies shadow main series or double-count.
        plan_branch = main_branch_id(session, config.project_id)
        event_types = (
            session.execute(
                select(EventType).where(
                    EventType.project_id == config.project_id,
                    EventType.branch_id == plan_branch,
                )
            )
            .scalars()
            .all()
        )
        groups = snapshot.get("group_results")
        group_payloads = groups if isinstance(groups, dict) else {}
        collected_type_ids = set(
            session.scalars(
                select(EventType.id).where(
                    EventType.project_id == config.project_id,
                    select(EventMetric.id)
                    .where(
                        EventMetric.scan_config_id == config.id,
                        EventMetric.event_type_id == EventType.id,
                    )
                    .exists(),
                )
            )
        )
        return (
            {
                event_type.name: _load_existing_generation_result(
                    session,
                    project_id=config.project_id,
                    event_type_id=event_type.id,
                    columns=columns,
                    config=config,
                    snapshot_col_meta=_snapshot_col_meta(group_payloads.get(event_type.name)),
                    produced_by_scan=(
                        event_type.name in group_payloads or event_type.id in collected_type_ids
                    ),
                )
                for event_type in event_types
            },
            None,
        )

    if config.event_type_id:
        return (
            {},
            _load_existing_generation_result(
                session,
                project_id=config.project_id,
                event_type_id=config.event_type_id,
                columns=columns,
                config=config,
                snapshot_col_meta=_snapshot_col_meta(snapshot.get("single_result")),
            ),
        )

    return {}, None
