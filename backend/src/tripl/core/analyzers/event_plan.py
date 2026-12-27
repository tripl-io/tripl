"""Pure event-planning logic shared by ``generate_events``, dry runs, and metrics collection.

Covers everything from breakdown rows through group rules with no ``Session``:
- ``variables_needed`` is ordered first-seen (not a set) because
  ``ensure_variable`` registers each variable with its first inferred type.
- ``normalize_variable_tokens`` runs only in ``generate_events`` after naming,
  so event identities do not depend on variable display names.
- Takes ``field_ids`` rather than ORM rows so dry runs can pass synthetic ids.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

from tripl.core import safe_regex
from tripl.core.analyzers._event_generator_merge import (
    EventGroupMatch,
    apply_event_group_rules,
    format_value,
    group_rule_guard,
)
from tripl.core.analyzers._event_generator_variables import (
    VariableObservation,
    sample_variable_values,
)
from tripl.core.analyzers.cardinality import BreakdownAnalysis
from tripl.core.analyzers.variable_detector import detect_variables
from tripl.core.name_template import NAME_FORMAT_PATTERN, NameFormatError, format_keys
from tripl.json_paths import (
    build_json_value,
    decode_json_path_value,
    format_json_path_value,
    object_property_paths,
)
from tripl.models.variable import VARIABLE_NAME_MAX_LENGTH
from tripl.models.variable_value import VariableValueKind

logger = logging.getLogger(__name__)

# How many events a single generation pass may create before it stops.
# Declared here so the real run and the dry-run cap at the same number instead of
# each spelling 10000 in its own module.
DEFAULT_MAX_EVENTS = 10000

# How many available column names a NameFormatError lists before summarising.
# A wide table can have hundreds of columns, and a longer list is unreadable.
# ``_NAME_FORMAT_ERROR_BUDGET`` caps the length in characters.
_AVAILABLE_KEYS_IN_ERROR = 10

# Character budget matching ``user_facing_error``'s 500-char right-truncation
# cap so long column names do not clip the "… and N more" tail. Declared here
# because ``core`` cannot import ``worker``; pinned by
# ``test_name_format_errors.test_error_budget_mirrors_the_curated_cap``.
_NAME_FORMAT_ERROR_BUDGET = 500

# Single ``{key}`` grammar imported from ``core.name_template``.
_FMT_PATTERN = NAME_FORMAT_PATTERN

# Database limit on ``events.name``.
_EVENT_NAME_MAX_LEN = 500

# How much of a single value the default name shows before it is elided.
_DEFAULT_NAME_VALUE_MAX_LEN = 80


def render_default_event_name(entries: Iterable[tuple[str, str]]) -> str:
    """The name a row gets when the scan has no ``event_name_format``.

    One segment per COLUMN, never per JSON path: this string is the
    ``Event.source_name`` the metric collector looks a row up by.
    """
    parts = []
    for key, value in entries:
        display = (
            value
            if len(value) <= _DEFAULT_NAME_VALUE_MAX_LEN
            else value[: _DEFAULT_NAME_VALUE_MAX_LEN - 3] + "..."
        )
        parts.append(f"{key}={display}")
    return " | ".join(parts)


def truncate_event_name(name: str) -> str:
    """Clamp a derived name to what ``events.name`` can hold."""
    if len(name) > _EVENT_NAME_MAX_LEN:
        return name[: _EVENT_NAME_MAX_LEN - 3] + "..."
    return name


def unnamed_skip_detail(count: int) -> str:
    """Format the summary line for rows skipped with an empty derived event name.

    Shared by ``plan_events`` and grouped dry runs (``worker.tasks.scan_dry_run``)
    so both surfaces use identical pluralized copy.
    """
    noun = "row" if count == 1 else "rows"
    return f"Skipped {count} {noun} whose derived event name was empty"


def absent_json_path_detail(keys: Sequence[str]) -> str:
    """Format the warning line for dotted JSON format keys absent from every row.

    ``name_row`` renders such a key as an empty segment. The scan cannot tell a
    quiet window from a renamed or mistyped path, so the operator must decide.
    """
    noun = "path" if len(keys) == 1 else "paths"
    segments = "an empty segment" if len(keys) == 1 else "empty segments"
    return (
        f"Event name format JSON {noun} not present on any row, "
        f"rendered as {segments}: {', '.join(keys)}"
    )


def event_name_format_columns(event_name_format: str | None) -> set[str]:
    """Return the placeholder keys an ``event_name_format`` references.

    The planner and the replay path in ``worker.tasks.metrics.generation`` use it to
    enumerate identity columns at any cardinality. To decide which columns must not
    be reserved or deleted, use :func:`name_format_base_columns`: a dotted key also
    needs its base column.
    """
    return set(format_keys(event_name_format)) if event_name_format else set()


def name_format_base_columns(event_name_format: str | None) -> set[str]:
    """Return warehouse column names a format needs a ``FieldDefinition`` for.

    Returns both the base column before the first dot (for JSON paths) and the
    full key (for dotted ClickHouse ``Nested`` columns like ``params.screen``).
    Shared by ``services.scans.scan_config_lookup`` and ``worker.utils.reserved_columns``.
    """
    keys = event_name_format_columns(event_name_format)
    return {key.split(".", 1)[0] for key in keys} | set(keys)


def json_name_format_keys(
    event_name_format: str | None,
    col_meta: Mapping[str, Mapping[str, Any]],
) -> tuple[str, ...]:
    """Return dotted format keys whose base column is JSON in ``col_meta``.

    ``name_row`` fills these with ``""`` when a row lacks the path. A key whose
    base column is missing or not JSON is left out, so the format raises unless a
    column has that full name. Do not restrict the keys to ``json_passthrough_paths``:
    a path absent from a quiet window would then fail the whole scan. ``plan_events``
    reports the paths that no row carried.
    """
    if not event_name_format:
        return ()
    keys: list[str] = []
    for key in format_keys(event_name_format):
        base, _, rest = key.partition(".")
        if not rest:
            continue
        meta = col_meta.get(base)
        if meta is not None and meta.get("is_json"):
            keys.append(key)
    return tuple(dict.fromkeys(keys))


@dataclass(frozen=True)
class VariableNeed:
    """A variable the plan needs, hoisted out of the column loop.

    ``generate_events`` turns each of these into an ``ensure_variable`` call; the
    dry-run counts them and writes nothing.
    """

    name: str
    inferred_type: str
    # The schema a new variable starts with. Only an object property sets one
    # (``{"type": "object"}``); the scan refines it from sampled objects later.
    json_schema: Mapping[str, Any] | None = field(default=None, compare=False)


# What a scan-created object property starts as, until its objects are sampled.
OBJECT_PROPERTY_SCHEMA: dict[str, Any] = {"type": "object"}


@dataclass(frozen=True)
class PlannedEvent:
    """One breakdown row resolved to a scan identity and its field values.

    ``name`` is the post-group-rule ``Event.source_name``. One entry is emitted
    per breakdown row; callers collapse duplicate names as needed.
    """

    name: str
    field_values: tuple[tuple[uuid.UUID, str, str], ...]
    matched_rule_name: str | None
    row_count: int | None


@dataclass
class EventPlan:
    col_meta: dict[str, dict[str, Any]] = field(default_factory=dict)
    events: list[PlannedEvent] = field(default_factory=list)
    variables_needed: list[VariableNeed] = field(default_factory=list)
    details: list[str] = field(default_factory=list)
    columns_analyzed: int = 0
    events_grouped: int = 0
    # Breakdown rows whose derived name came out empty and were therefore not
    # planned at all. Counted rather than silently dropped: the
    # operator's next question is which rows, and the answer is the name format
    # or the base query.
    events_unnamed: int = 0
    # Set only when ``max_events`` was supplied AND hit. ``generate_events``
    # passes no cap and applies its own against the events it actually creates.
    truncated: bool = False


def _value_kind_for(observed_count: int, cardinality_threshold: int) -> str:
    """Classify a true distinct count as ``low`` or ``high`` (0 maps to ``high``).

    Use only for real distinct counts, never capped samples: JSON-path samples
    hardcode ``high`` because ``low`` claims an exhaustive value list.
    """
    if 0 < observed_count <= cardinality_threshold:
        return VariableValueKind.low.value
    return VariableValueKind.high.value


def plan_column_meta(
    analysis: BreakdownAnalysis,
    field_ids: Mapping[str, uuid.UUID],
    *,
    cardinality_threshold: int = 100,
    event_type_column: str | None = None,
    time_column: str | None = None,
    event_name_format: str | None = None,
    reserved_columns: Collection[str] | None = None,
    json_path_samples: Mapping[str, Mapping[str, Sequence[str]]] | None = None,
    documented_json_paths: Collection[str] = (),
) -> tuple[dict[str, dict[str, Any]], list[VariableNeed], list[str], int]:
    """Build ``(col_meta, variables_needed, details, columns_analyzed)`` per column.

    ``json_path_samples`` holds config-wide examples, not this group's values, so
    JSON-path variables are always ``high``. Do not add paths to the metric query to
    get their values: every selected column is a grouping key, and exceeding
    ``metrics_row_limit`` fails the collection. Nested objects fold into one property,
    except kept paths, name-format keys and ``documented_json_paths``.
    """
    col_meta: dict[str, dict[str, Any]] = {}
    variables_needed: list[VariableNeed] = []
    seen_variables: set[tuple[str, str]] = set()
    details: list[str] = []
    columns_analyzed = 0

    def need_variable(
        name: str, inferred_type: str, json_schema: Mapping[str, Any] | None = None
    ) -> bool:
        # A token the variables table cannot store would fail the INSERT with a
        # DataError on PostgreSQL (SQLite ignores VARCHAR length), and that error
        # would fail the whole run on every tick while the key stays in the
        # window. A JSON map keyed by user-typed text produces such keys, so the
        # token is dropped and reported instead.
        if len(name) > VARIABLE_NAME_MAX_LENGTH:
            message = (
                f"Skipped variable {name[:60]!r}…: longer than "
                f"{VARIABLE_NAME_MAX_LENGTH} characters"
            )
            if message not in details:
                details.append(message)
            return False
        key = (name, inferred_type)
        if key in seen_variables:
            return True
        seen_variables.add(key)
        variables_needed.append(
            VariableNeed(name=name, inferred_type=inferred_type, json_schema=json_schema)
        )
        return True

    # Columns referenced by the event-name format are the event's identity, so they must be
    # enumerated (one event per distinct value) even when high-cardinality — otherwise they
    # collapse into a single ${col} template and every row dedups to one event.
    name_columns = event_name_format_columns(event_name_format)
    n_reg = len(analysis.reg_names)
    json_value_index = {
        name: n_reg + len(analysis.json_names) + idx
        for idx, name in enumerate(analysis.json_value_names)
    }
    # Full ``column.path`` tokens that must stay dotted leaves: the kept
    # values and the name format read them one by one.
    pinned_tokens = {*json_value_index, *name_columns}
    # Membership is tested once per column; a list argument would make the loop
    # quadratic on a wide table.
    reserved = frozenset(reserved_columns or ())

    for col_name, card_result in analysis.results.items():
        if col_name == event_type_column:
            continue
        if col_name == time_column:
            continue

        fd_id = field_ids.get(col_name)
        if fd_id is None:
            # Do not warn about a column with no value in these rows (``count``
            # excludes NULLs): a grouped scan sees every column of the query, even
            # those this event type never uses. Do not warn about a ``reserved``
            # column: it is kept out of the catalog on purpose. A reserved column
            # that has a FieldDefinition is processed normally below.
            if card_result.count > 0 and col_name not in reserved:
                details.append(f"Skipped column {col_name!r}: no matching field definition")
            continue

        columns_analyzed += 1
        meta: dict[str, Any] = {"fd_id": fd_id, "col_name": col_name}

        if card_result.json_path_combos is not None:
            meta["is_json"] = True
            all_paths: set[str] = set()
            passthrough_paths: list[str] = []
            variable_observations: list[VariableObservation] = []
            path_samples: Mapping[str, Sequence[str]] = {}
            if json_path_samples is not None:
                path_samples = json_path_samples.get(col_name) or {}
            for combo in card_result.json_path_combos:
                for path in combo:
                    all_paths.add(path)
            prefix = f"{col_name}."
            object_paths = object_property_paths(
                all_paths,
                pinned=[
                    token.removeprefix(prefix)
                    for token in pinned_tokens
                    if token.startswith(prefix)
                ],
                documented=[
                    token.removeprefix(prefix)
                    for token in documented_json_paths
                    if token.startswith(prefix)
                ],
            )
            meta["json_object_paths"] = object_paths
            # A folded leaf plans its object instead; each object is planned once.
            property_paths = sorted({object_paths.get(path, path) for path in all_paths})
            object_roots = set(object_paths.values())
            for path in property_paths:
                full_path = f"{col_name}.{path}"
                if full_path in json_value_index:
                    passthrough_paths.append(full_path)
                    continue
                is_object = path in object_roots
                if not need_variable(
                    full_path,
                    "json" if is_object else "string",
                    OBJECT_PROPERTY_SCHEMA if is_object else None,
                ):
                    continue
                # Sampled JSON values are always ``high``: the sampler returns
                # capped examples rather than a true COUNT(DISTINCT), so ``low``
                # ("All values") would falsely claim an exhaustive enumeration.
                sampled = list(path_samples.get(path) or ())
                value_kind = VariableValueKind.high.value
                variable_observations.append(
                    VariableObservation(
                        name=full_path,
                        source_column=full_path,
                        value_kind=value_kind,
                        observed_count=len(sampled),
                        values=sample_variable_values(sampled, value_kind),
                    )
                )
            meta["json_passthrough_paths"] = passthrough_paths
            meta["variable_observations"] = variable_observations
            logger.info(
                f"  {col_name}: JSON, {len(card_result.json_path_combos)} path combos, "
                f"{len(property_paths) - len(passthrough_paths)} variables"
            )
        else:
            meta["is_json"] = False
            # Force enumeration for event-name columns regardless of cardinality.
            force_enumerate = col_name in name_columns
            meta["is_low"] = card_result.is_low or force_enumerate
            if not card_result.is_low and not force_enumerate:
                pattern = detect_variables(
                    col_name, card_result.sample_values, cardinality_threshold
                )
                regular_variable_observations: list[VariableObservation] = []
                for var in pattern.variables:
                    if not need_variable(var.name, var.inferred_type):
                        continue
                    observed_count = var.distinct_count or len(var.values)
                    value_kind = _value_kind_for(observed_count, cardinality_threshold)
                    regular_variable_observations.append(
                        VariableObservation(
                            name=var.name,
                            source_column=col_name,
                            value_kind=value_kind,
                            observed_count=observed_count,
                            values=sample_variable_values(var.values, value_kind),
                        )
                    )
                meta["template"] = pattern.template
                meta["variable_observations"] = regular_variable_observations

        col_meta[col_name] = meta

    return col_meta, variables_needed, details, columns_analyzed


@dataclass(frozen=True)
class RowNaming:
    """Where a statement's cells are, and the scan's naming rules over them."""

    reg_index: Mapping[str, int]
    json_index: Mapping[str, int]
    n_reg: int
    json_value_names: Sequence[str]
    event_name_format: str | None
    event_group_rules: Sequence[Mapping[str, object]] | None
    event_type_column: str | None
    time_column: str | None
    # One per statement: a rule pattern that timed out on a row is not run again.
    group_guard: safe_regex.PatternGuard = field(default_factory=group_rule_guard)

    @cached_property
    def json_value_index(self) -> dict[str, int]:
        offset = self.n_reg + len(self.json_index)
        return {name: offset + idx for idx, name in enumerate(self.json_value_names)}


@dataclass(frozen=True)
class JsonCell:
    """One JSON column of one row: its sorted leaf paths and the kept values."""

    paths: list[str]
    preserved_values: dict[str, object]


@dataclass(frozen=True)
class NamedRow:
    # The scan identity: the formatted name after group rules. May be empty.
    name: str
    group_match: EventGroupMatch
    # What the name was built from, per column. A JSON column's is its unfolded
    # leaf template, not the folded one an event stores.
    values: dict[str, str]
    json_cells: dict[str, JsonCell]
    # The format's dotted JSON placeholders this row had a value for.
    carried_json_keys: frozenset[str]


def name_row(
    row: Sequence[object], col_meta: Mapping[str, Mapping[str, Any]], naming: RowNaming
) -> NamedRow | None:
    """Derive one warehouse row's event identity, or ``None`` if no column resolves.

    Shared by ``plan_events`` and the metric collector so stored ``source_name``
    values match lookup keys. Leaves folded JSON templates to ``plan_events``.
    """
    values: dict[str, str] = {}
    json_cells: dict[str, JsonCell] = {}
    for col_name, meta in col_meta.items():
        if meta.get("is_json"):
            j = naming.json_index.get(col_name)
            if j is None:
                continue
            raw_paths = row[naming.n_reg + j]
            if isinstance(raw_paths, (list, tuple)):
                paths = sorted(str(path) for path in raw_paths)
            else:
                paths = [str(raw_paths)] if raw_paths else []
            cell = JsonCell(
                paths=paths,
                preserved_values={
                    full_path: decode_json_path_value(row[naming.json_value_index[full_path]])
                    for full_path in (meta.get("json_passthrough_paths") or () if paths else ())
                    if full_path in naming.json_value_index and full_path.startswith(f"{col_name}.")
                },
            )
            json_cells[col_name] = cell
            values[col_name] = build_json_value(
                col_name, paths, preserved_values=cell.preserved_values
            )
        elif meta.get("is_low"):
            i = naming.reg_index.get(col_name)
            if i is not None:
                values[col_name] = format_value(row[i])
        elif isinstance(template := meta.get("template"), str):
            values[col_name] = template

    if not values:
        return None

    carried_json_keys: frozenset[str] = frozenset()
    if naming.event_name_format:
        kwargs = dict(values)
        # The event type column never has a ``col_meta`` entry, but a format may
        # name it: ``reserved_catalog_columns`` un-reserves it then. Read off the
        # row, so the column still gets no field value.
        event_type_column = naming.event_type_column
        if event_type_column and event_type_column in event_name_format_columns(
            naming.event_name_format
        ):
            et_idx = naming.reg_index.get(event_type_column)
            if et_idx is not None:
                kwargs.setdefault(event_type_column, format_value(row[et_idx]))
        for col_name, cell in json_cells.items():
            for path in cell.paths:
                full_path = f"{col_name}.{path}"
                value_idx = naming.json_value_index.get(full_path)
                kwargs[full_path] = (
                    f"${{{full_path}}}"
                    if value_idx is None
                    else format_json_path_value(row[value_idx])
                )
        # A placeholder whose path this row lacks is an empty segment, like a
        # NULL regular column.
        json_keys = json_name_format_keys(naming.event_name_format, col_meta)
        carried_json_keys = frozenset(key for key in json_keys if key in kwargs)
        for key in json_keys:
            kwargs.setdefault(key, "")
        name = _apply_name_format(naming.event_name_format, kwargs)
    else:
        name = render_default_event_name(values.items())
    name = truncate_event_name(name)

    if naming.event_group_rules:
        # The whole row, not only the columns with a field definition: a rule
        # column is reserved, so it never enters ``col_meta``.
        raw_values = raw_values_from_row(
            row,
            reg_index=naming.reg_index,
            json_index=naming.json_index,
            n_reg=naming.n_reg,
            json_value_names=naming.json_value_names,
            event_type_column=naming.event_type_column,
            time_column=naming.time_column,
        )
        raw_values["__event_name"] = name
        raw_values.setdefault("event_name", name)
        group_match = apply_event_group_rules(
            name, raw_values, naming.event_group_rules, guard=naming.group_guard
        )
    else:
        group_match = EventGroupMatch(event_name=name)
    return NamedRow(
        name=group_match.event_name,
        group_match=group_match,
        values=values,
        json_cells=json_cells,
        carried_json_keys=carried_json_keys,
    )


def plan_events(
    analysis: BreakdownAnalysis,
    field_ids: Mapping[str, uuid.UUID],
    *,
    cardinality_threshold: int = 100,
    event_type_column: str | None = None,
    time_column: str | None = None,
    event_name_format: str | None = None,
    event_group_rules: Sequence[Mapping[str, object]] | None = None,
    reserved_columns: Collection[str] | None = None,
    max_events: int | None = None,
    json_path_samples: Mapping[str, Mapping[str, Sequence[str]]] | None = None,
    documented_json_paths: Collection[str] = (),
) -> EventPlan:
    """Resolve breakdown rows into planned event identities without DB writes.

    ``max_events`` defaults to uncapped (``generate_events`` caps created rows;
    dry runs pass :data:`DEFAULT_MAX_EVENTS`). Names use unfolded leaf templates
    (matching collector ``source_name``), while stored JSON values fold objects.
    """
    col_meta, variables_needed, details, columns_analyzed = plan_column_meta(
        analysis,
        field_ids,
        cardinality_threshold=cardinality_threshold,
        event_type_column=event_type_column,
        time_column=time_column,
        event_name_format=event_name_format,
        reserved_columns=reserved_columns,
        json_path_samples=json_path_samples,
        documented_json_paths=documented_json_paths,
    )
    plan = EventPlan(
        col_meta=col_meta,
        variables_needed=variables_needed,
        details=details,
        columns_analyzed=columns_analyzed,
    )
    if not col_meta:
        plan.details.append("No columns matched field definitions")
        return plan

    naming = RowNaming(
        reg_index={name: i for i, name in enumerate(analysis.reg_names)},
        json_index={name: i for i, name in enumerate(analysis.json_names)},
        n_reg=len(analysis.reg_names),
        json_value_names=analysis.json_value_names,
        event_name_format=event_name_format,
        event_group_rules=event_group_rules,
        event_type_column=event_type_column,
        time_column=time_column,
    )
    json_format_keys = json_name_format_keys(event_name_format, col_meta)
    distinct_names: set[str] = set()
    unnamed_rows = 0
    rows_examined = 0
    # Which of ``json_format_keys`` some row of this analysis actually carried.
    # The complement is reported below; see ``absent_json_path_detail``.
    carried_json_keys: set[str] = set()

    for row in analysis.rows:
        if max_events is not None and len(distinct_names) >= max_events:
            plan.truncated = True
            plan.details.append(f"Reached max_events limit ({max_events})")
            break

        rows_examined += 1
        named = name_row(row, col_meta, naming)
        if named is None:
            unnamed_rows += 1
            continue
        carried_json_keys |= named.carried_json_keys
        event_name = named.name
        group_match = named.group_match
        if group_match.matched_rule_name is not None:
            plan.events_grouped += 1

        field_values: list[tuple[uuid.UUID, str, str]] = []
        for col_name, value in named.values.items():
            meta = col_meta[col_name]
            if meta["is_json"]:
                # A JSON column stores the folded template, and keeps it under a
                # group rule: the rule's regex literal would replace every
                # ``${col.path}`` token, and ``_move_variable_contexts`` deletes
                # a context whose target value no longer names its variable.
                cell = named.json_cells[col_name]
                if meta["json_object_paths"]:
                    value = build_json_value(
                        col_name,
                        cell.paths,
                        preserved_values=cell.preserved_values,
                        property_paths=meta["json_object_paths"],
                    )
            else:
                value = group_match.field_value_overrides.get(col_name, value)
            field_values.append((meta["fd_id"], col_name, value))

        # Skip only ``""`` (strict falsiness, not ``.strip()`` or empty segments
        # like ``"::"``) to match the collector's ``if event_name:`` gate in
        # ``chunk_processing`` and ``metric_rows``. Must run after group rules
        # (which can rescue empty names) and before ``distinct_names``.
        if not event_name:
            unnamed_rows += 1
            continue

        distinct_names.add(event_name)
        plan.events.append(
            PlannedEvent(
                name=event_name,
                field_values=tuple(field_values),
                matched_rule_name=group_match.matched_rule_name,
                row_count=breakdown_row_count(analysis, row),
            )
        )

    if unnamed_rows:
        plan.events_unnamed = unnamed_rows
        plan.details.append(unnamed_skip_detail(unnamed_rows))

    # Only when the whole analysis was read: a run that stopped at ``max_events``
    # has rows it never looked at, and a path those rows carry is not absent.
    # An analysis with no rows at all says nothing about any path either.
    if json_format_keys and rows_examined and not plan.truncated:
        absent_keys = [key for key in json_format_keys if key not in carried_json_keys]
        if absent_keys:
            plan.details.append(absent_json_path_detail(absent_keys))

    return plan


def breakdown_row_count(analysis: BreakdownAnalysis, row: tuple[object, ...]) -> int | None:
    """Extract the trailing ``_cnt`` column appended by ``BaseAdapter.get_full_breakdown``.

    Returns ``None`` when ``row`` carries no trailing count column (such as
    hand-built test rows) or the final cell is non-numeric.
    """
    row_width = len(analysis.reg_names) + len(analysis.json_names) + len(analysis.json_value_names)
    if len(row) <= row_width:
        return None
    raw = row[-1]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return int(raw)


def raw_values_from_row(
    row: Sequence[object],
    *,
    reg_index: Mapping[str, int],
    json_index: Mapping[str, int],
    n_reg: int,
    json_value_names: Sequence[str],
    event_type_column: str | None,
    time_column: str | None,
) -> dict[str, str]:
    """Extract all row values for group-rule matching, including reserved columns.

    Takes index maps so the sync metric collector runs the same code without a
    :class:`BreakdownAnalysis`. Keeps absent declared JSON paths as ``"null"``
    (short-circuiting ``json.loads``) so planner and collector dicts match.
    """
    values: dict[str, str] = {}

    for col_name, idx in reg_index.items():
        # A no-op on the collector side (the metric query strips the time column
        # before the index is built) and load-bearing on the planner side.
        if col_name == time_column:
            continue
        values[col_name] = format_value(row[idx])

    for col_name, idx in json_index.items():
        if col_name in (event_type_column, time_column):
            continue
        paths = row[n_reg + idx]
        if isinstance(paths, (list, tuple)):
            values[col_name] = ",".join(sorted(str(path) for path in paths))
        elif paths:
            values[col_name] = str(paths)

    value_offset = n_reg + len(json_index)
    for idx, full_path in enumerate(json_value_names):
        base_col = full_path.partition(".")[0]
        if base_col not in json_index or base_col in (event_type_column, time_column):
            continue
        raw_value = row[value_offset + idx]
        # ``format_json_path_value`` renders a JSON null as "null", and so does a
        # JSON string "null"; short-circuiting the parse is byte-identical.
        if isinstance(raw_value, str) and raw_value == "null":
            values[full_path] = "null"
        else:
            values[full_path] = format_json_path_value(raw_value)

    return values


def _summarize_keys(kwargs: dict[str, str], budget: int) -> str:
    """Format available keys within ``_AVAILABLE_KEYS_IN_ERROR`` and ``budget`` chars.

    The character budget keeps long column names from being right-truncated by
    ``user_facing_error`` before the "… and N more" tail.
    """
    names = sorted(kwargs)
    if not names:
        # "Available keys: " with nothing after it reads like a formatting bug.
        return "(none)"

    def rendered(shown: list[str]) -> str:
        remaining = len(names) - len(shown)
        tail = f" … and {remaining} more" if remaining else ""
        return f"{', '.join(shown)}{tail}"

    shown: list[str] = []
    for name in names[:_AVAILABLE_KEYS_IN_ERROR]:
        # A single name wider than the budget is kept anyway: a truncated first
        # name still beats "Available keys: " with nothing after it.
        if shown and len(rendered([*shown, name])) > budget:
            break
        shown.append(name)
    return rendered(shown)


def _apply_name_format(fmt: str, kwargs: dict[str, str]) -> str:
    """Replace {key} placeholders, supporting keys with dots like {event.category}.

    Raises :class:`NameFormatError` when the row cannot supply a placeholder;
    ``worker.tasks._errors.user_facing_error`` surfaces that message verbatim,
    so no caller needs a wrapper.
    """
    missing: list[str] = []

    def _replacer(m: re.Match[str]) -> str:
        key = m.group(1)
        if key in kwargs:
            return kwargs[key]
        missing.append(key)
        return m.group(0)

    result = _FMT_PATTERN.sub(_replacer, fmt)
    if missing:
        # Prefix ``"Scan failed"`` is required by ``frontend/src/lib/scanError.ts``
        # to surface the message verbatim. Missing keys come first (deduped) because
        # ``user_facing_error`` truncates at 500 characters from the right.
        unique_missing = list(dict.fromkeys(missing))
        head = (
            f"Scan failed: the event name format references unknown keys: "
            f"{', '.join(unique_missing)}. Available keys: "
        )
        raise NameFormatError(head + _summarize_keys(kwargs, _NAME_FORMAT_ERROR_BUDGET - len(head)))
    return result
