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
from datetime import datetime, timedelta
from typing import cast

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from tripl.core.adapters.base import ColumnInfo
from tripl.core.analyzers._event_generator_variables import (
    VARIABLE_VALUE_SAMPLE_LIMIT,
    VariableIndex,
    build_variable_index,
)
from tripl.core.analyzers._json_object_properties import is_object_property
from tripl.core.analyzers.cardinality import _is_json_type
from tripl.core.analyzers.event_generator import GenerationResult, event_name_format_columns
from tripl.core.intervals import get_interval
from tripl.core.name_template import VARIABLE_TOKEN_PATTERN
from tripl.core.plan_scope import main_branch_id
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
from tripl.worker.utils.event_types import ensure_event_type_with_fields
from tripl.worker.utils.scan_naming import scan_group_column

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


def _iter_window_chunks(
    time_from: datetime,
    time_to: datetime,
    *,
    interval_delta: timedelta,
    chunk_interval_code: str | None,
) -> list[tuple[datetime, datetime]]:
    """Split ``[time_from, time_to)`` into interval-aligned sub-windows.

    Each chunk spans ``chunk_interval_code`` worth of wall-clock, rounded down to
    a whole number of buckets (never below one bucket). This bounds the per-query
    range so a long replay runs several queries instead of one that times out.
    ``chunk_interval_code`` of ``None`` keeps the legacy single-query behavior.
    Boundaries stay interval-aligned because ``time_from``/``time_to`` come from
    ``_floor_to_interval``/``_ceil_to_interval`` — which bin on
    ``core.bucketing.floor_to_bucket``'s grid, weeks from Monday included — and
    the step is a whole multiple of the interval, so no bucket is ever split
    across two chunks. That last claim only became true once the window helpers
    stopped anchoring weeks at 2000-01-01, a Saturday: a
    Saturday-bounded weekly replay wrote a full Monday bucket from one chunk and
    then overwrote it with the two-day tail from the next.
    """
    if chunk_interval_code is None or time_from >= time_to:
        return [(time_from, time_to)]

    chunk_delta = get_interval(chunk_interval_code).delta
    buckets_per_chunk = max(1, int(chunk_delta // interval_delta))
    step = interval_delta * buckets_per_chunk

    chunks: list[tuple[datetime, datetime]] = []
    cursor = time_from
    while cursor < time_to:
        chunk_to = min(cursor + step, time_to)
        chunks.append((cursor, chunk_to))
        cursor = chunk_to
    return chunks


# The body moved to ``worker.utils.event_types`` so the scan
# task can create the same rows without importing this package (that import
# would pull the whole ``collect_metrics`` task graph into ``worker.tasks.scan``).
# The private name stays bound here because ``catalog_sync`` and the metrics
# tests reach for it by this path, and moving them is churn for no benefit.
_ensure_event_type_with_fields = ensure_event_type_with_fields


def _field_template(values: list[str]) -> str | None:
    """Return an existing variable template for high-cardinality replay fields.

    Replay does not run cardinality analysis, but generated events persist the
    template values that analysis produced earlier. Reusing those templates lets
    no-format scans still match rows such as ``user_id=123`` to catalog events
    named with ``user_id=${user_id}``.
    """
    templates = sorted({value for value in values if _VARIABLE_TEMPLATE_PATTERN.search(value)})
    return templates[0] if len(templates) == 1 else None


def _warehouse_token_candidates(token: str, variable_index: VariableIndex) -> list[str]:
    """Strings that might name where ``${token}``'s value lives, best first.

    The token itself leads: a field value still carrying a raw ``${column.path}``
    needs no lookup at all, and that population is the one replay has always been
    able to sample. Everything after it comes from the variable the token
    resolves to — ``source_name``, then bindings, then the display name — because
    a token is a LABEL, not an address. Since the scan began shortening
    scan-created names (``property.Aalter`` -> ``aalter``, identity kept on
    ``source_name``), the two answers differ for almost every variable, and
    reading the label as an address is why a shortened variable could never be
    sampled.
    """
    variable = variable_index.resolve(token)
    if variable is None:
        return [token]
    source_tokens = VariableIndex.source_tokens_of(variable)
    return [token, *(other for other in source_tokens if other != token)]


# How many JSON paths replay is willing to let one column carry. Each path
# becomes its own extract expression in the bucketed-counts SELECT and its own
# cell in every row that comes back, so the map's width is a warehouse cost paid
# once per row of the whole replay window.
#
# The augmentation below used to be bounded by accident: only a field value
# still holding a raw ``${column.path}`` could contribute, and after names were
# shortened almost none did. Resolving tokens through the variable index removes
# that accident — on the project this was measured against, a single JSON column
# backs over a thousand derived variables — so the bound has to be stated
# instead of assumed. Paths the scan config asked for are counted but never
# dropped: the cap only ever refuses a NEW path.
_MAX_REPLAY_JSON_PATHS_PER_COLUMN = 200


class _ReplayJsonPathMap:
    """The one gate a JSON path passes through on its way into replay's map.

    Validation lives here rather than at the call site because these strings are
    interpolated into the adapter's JSON-path expression and the candidates now
    reaching it include ``bindings`` — user-editable text — not just tokens the
    scan itself wrote. Dedup and the per-column cap sit in the same place for the
    same reason: one object to reason about what the map can end up containing.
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
    """Greedy replay mode: include JSON paths referenced by ${token} tokens.

    This lets replay collect concrete values for JSON-bound variables even if the
    scan config's json_value_paths does not list those paths explicitly. Each
    token is resolved to its variable's warehouse home first (see
    ``_warehouse_token_candidates``); only the first candidate that lands is
    admitted, so a variable widens the query by one path, not by one per binding.
    """
    if not json_columns or not replay_events:
        return json_value_path_map

    path_map = _ReplayJsonPathMap(json_value_path_map, json_columns=json_columns)
    for event in replay_events:
        for field_value in event.field_values:
            for token in _VARIABLE_NAME_PATTERN.findall(field_value.value):
                variable = variable_index.resolve(token)
                if variable is not None and is_object_property(variable):
                    # An object property (F23.4e): extracting it would make a
                    # whole object a grouping key of every replay row. Its
                    # values come from the sampler's whole objects instead.
                    continue
                for candidate in _warehouse_token_candidates(token, variable_index):
                    if path_map.admit(candidate):
                        break

    for column in sorted(path_map.capped_columns):
        # The operator-facing half of the cap: without this, a project past it
        # sees the same "no observed values" symptom this ticket started from,
        # with nothing in the log to distinguish it from a resolution failure.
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
    """Everything replay may have to resolve a ``${token}`` back to.

    Delegating to ``build_variable_index`` instead of keeping a name-keyed dict
    is strictly wider in the one direction that matters: the scan writes a
    shortened display name and keeps the raw path on ``source_name``/
    ``bindings``, so a name-only lookup could only answer for the tokens the
    scan has stopped writing. The index also adopts a hand-authored
    ``${variant}`` through the binding its author attached to it, which the dict
    never could. Kept as a named step of the replay path — ``catalog_sync``
    calls it — even though the body is now one delegation.
    """
    return build_variable_index(session, project_id=project_id, branch_id=branch_id)


def _row_value_for_variable(
    variable: Variable,
    *,
    data_row: tuple[object, ...],
    reg_index: dict[str, int],
    json_value_index: dict[str, int],
) -> tuple[str, str] | None:
    """Locate this variable's value in one warehouse row: (source token, value).

    Walks the variable's source tokens most-authoritative first and takes the
    first that ADDRESSES a cell in this row — ``source_name``, then a binding,
    then the display name. Addressing, not "has a value", is the test for a
    regular column: an existing column that is NULL in this row is a real
    observation (recorded as ``""``, as it always was), and treating it as a miss
    would let a stale binding answer for a column that is present and empty. A
    JSON extract does not get that benefit because a null extract and an absent
    path are indistinguishable at this point, so it falls through to the next
    candidate.

    A binding therefore only ever answers when ``source_name`` cannot, which is
    what makes a binding that points at a different column safe: it is a
    fallback address, not a competing one.

    A JSON extract arrives as JSON text (``'"search"'`` — Postgres casts the
    extract with ``::text``, ClickHouse wraps it in ``toJSONString``), so it is
    rendered through ``format_json_path_value``, the same rendering the breakdown
    rows and the replay JSON sampler give the very same cell. Kept as raw text,
    the one value landed in a context twice: ``search`` from the sampler and
    ``"search"`` from this walk.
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
            # Excluding a variable FREEZES its observed values; it no longer
            # deletes them (``variable_service.update_variable`` sets the flag
            # and purges nothing). So the rows this sampler would reach are the
            # ones the popover badges "Excluded" and presents as a finished
            # reading — a low context there still promises "All values" — and
            # what these entries feed, ``_merge_replay_variable_samples``, grows
            # exactly that: it unions new values in and raises
            # ``observed_count``. Sampling an excluded variable would
            # therefore keep enlarging a surface the UI calls frozen, after the
            # operator asked scanning to stop. The scan path asks the same flag
            # in ``record_variable_contexts`` and the JSON-path sampler asks it
            # in ``_unfilled_json_path_candidates``; replay is the third door
            # and was the one left open.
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
        if current is None:
            kind = (
                VariableValueKind.low.value
                if len(values) <= cardinality_threshold
                else VariableValueKind.high.value
            )
            new_row = VariableValue(
                id=uuid.uuid4(),
                project_id=project_id,
                variable_id=cast(uuid.UUID, payload["variable_id"]),
                event_id=cast(uuid.UUID, payload["event_id"]),
                field_definition_id=cast(uuid.UUID, payload["field_definition_id"]),
                source_column=cast(str, payload["source_column"]),
                value_kind=kind,
                observed_count=len(values),
                values=(
                    values
                    if kind == VariableValueKind.low.value
                    else values[:VARIABLE_VALUE_SAMPLE_LIMIT]
                ),
            )
            if branch_id is not None:
                new_row.branch_id = branch_id
            session.add(new_row)
            touched.add(key)
            continue

        if current.value_kind == VariableValueKind.low.value:
            # A low context promises the reader "All values" — the popover says
            # exactly that — so this list must not be trimmed to a sample the
            # way the high branch is, or the badge starts lying. What it can do
            # is stop being low: the kind means "fewer distinct values than the
            # threshold", and merging window after window is precisely how a
            # column that once looked low grows past it. So the threshold, not
            # a sample size, is the bound here; crossing it demotes the row and
            # the sample cap then applies — the same rule the new-row branch
            # above uses on first write. Without this the list grew forever.
            merged = _extend_unique_values(current.values or [], values)
            # Counted BEFORE any truncation, because the two columns answer
            # different questions: ``values`` is what we can show, and
            # ``observed_count`` is how many distinct values were seen. Taking
            # the count off the truncated list makes a row that has just seen
            # its 101st value report 100 — the sample size masquerading as a
            # measurement.
            distinct_seen = len(merged)
            # The demotion is its own reason to write, not a rider on the values
            # changing: a row holding 20 values that this merge grows past the
            # threshold truncates straight back to the same 20, so comparing
            # lists alone would report "nothing happened" about a row whose kind
            # just changed — and leave it out of the run's touched count.
            demoted = distinct_seen > cardinality_threshold
            if demoted:
                payload["values"] = merged
                merged = merged[:VARIABLE_VALUE_SAMPLE_LIMIT]
            # And the count is a third reason, for the same reason the demotion
            # is a second one: a row whose stored count sits below the distinct
            # values it already holds — the scan path can write one, since it
            # maxes two observations' counts while unioning their values — would
            # otherwise never be corrected by a merge that shows it nothing new.
            count_grew = distinct_seen > current.observed_count
            if demoted or count_grew or merged != (current.values or []):
                if demoted:
                    current.value_kind = VariableValueKind.high.value
                current.values = merged
                current.observed_count = max(current.observed_count, distinct_seen)
                touched.add(key)
        else:
            # Existing high-cardinality contexts still benefit from sampled
            # examples in replay results (bounded list for UI visibility).
            # Same split as the low branch: count every distinct value seen,
            # store only the sample.
            merged = _extend_unique_values(current.values or [], values)
            distinct_seen = len(merged)
            payload["values"] = merged
            merged = merged[:VARIABLE_VALUE_SAMPLE_LIMIT]
            # The count growing is this branch's own reason to write, and here it
            # is the ONLY one that can ever fire again on a row already holding
            # the sample cap: from that moment the truncated list is identical
            # every run, so a values-only test freezes ``observed_count`` at
            # whatever it was when the row filled up — which is the one number
            # counting before truncation exists to keep honest, and fixing one
            # sibling and not the other is how the pair drifts apart. Both
            # conditions together are exactly "this write would change the row",
            # so ``touched`` still counts changes rather than visits.
            count_grew = distinct_seen > current.observed_count
            if count_grew or merged != (current.values or []):
                current.values = merged
                current.observed_count = max(current.observed_count, distinct_seen)
                touched.add(key)

    return touched


def _sampled_values_for_variable(
    variable: Variable,
    values_by_token: dict[str, list[str]],
) -> tuple[str, list[str]] | None:
    """First of this variable's source tokens the sampler found values for.

    The ``json_path_samples`` twin of ``_row_value_for_variable``: same
    most-authoritative-first walk, a different table to look in. Kept separate
    rather than generalized — folding two lookups this small into one shape
    would hide which of them the caller is actually asking about.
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
    """Sample from paths the warehouse volunteered, without a second query.

    The cheaper of the two replay sampling routes: ``get_json_path_samples``
    already walked the JSON columns, so this only has to attribute what came
    back. It is keyed by warehouse address for the same reason
    ``_accumulate_replay_variable_samples`` is, and was broken for the same
    reason — a shortened token never matched a ``column.path`` key.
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

    A column's cardinality verdict changes between scans, so one catalog can
    hold events named under several ``col_meta`` versions. ``col_meta`` is tried
    first, then each fallback, and the first name the catalog knows wins.

    ``produced_by_scan`` is False for an event type of a grouped replay that the
    scan has no record of producing. Its rows still match, but its events must
    not shape what the replay queries or samples: they may belong to other scans.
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
    # Only ``run_scan`` writes ``generation_snapshot``; collections, replays and
    # event-group applies complete jobs on the same config without it, so the
    # filter is on the key and not on the newest completed job.
    #
    # ``.as_string()`` is load-bearing and must not be "simplified" to bare
    # indexed access: ``result_summary`` is ``sa.JSON``, not JSONB, so ``has_key``
    # is unavailable, and ``result_summary["generation_snapshot"]`` compiles to
    # ``JSON_QUOTE(JSON_EXTRACT(...))`` on SQLite — where ``json_quote(NULL)`` is
    # the TEXT ``'null'``, so the predicate is true for every row and the whole
    # filter a no-op under the test database. ``.as_string()`` gives ``->>`` on
    # Postgres and bare ``JSON_EXTRACT`` on SQLite; both are SQL NULL when the key
    # is absent. ``nullslast()`` because Postgres orders DESC NULLS FIRST.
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
        # Branch-scoped, like catalog_sync's own lookup. A working branch
        # deep-copies event types under the SAME names, so an unscoped query
        # feeding a name-keyed dict lets the branch copy win: the main-plan
        # series then stops at the last write and the detector reads it as
        # "dropped to zero", while a bucket holding rows from both branches
        # double-counts. Documented at length on
        # ``tasks.main_plan_event_types_by_name``; the replay path was the one
        # place still missing it.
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
