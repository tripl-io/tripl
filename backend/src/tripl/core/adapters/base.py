from __future__ import annotations

import abc
import logging
import math
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime
from typing import Self

import regex

from tripl.core import safe_regex
from tripl.core.adapters.errors import WarehouseCapabilityError
from tripl.core.adapters.sql_common import validate_identifier_column
from tripl.core.json_string_columns import JSON_STRING_UNSUPPORTED
from tripl.json_paths import (
    decode_json_path_value,
    extract_json_path,
    flatten_json_paths,
    format_json_path_value,
    json_scalar_text,
    split_property_field,
)
from tripl.models.domain_enums import MetricAggregation

logger = logging.getLogger(__name__)

# float() raises ValueError on malformed strings and TypeError on non-coercible
# inputs; catch both when coercing a sampled field value to a number.
_NUMERIC_PARSE_ERRORS = (TypeError, ValueError)


@dataclass
class ColumnInfo:
    name: str
    type_name: str
    is_nullable: bool = False


@dataclass(frozen=True)
class AggregateSpec:
    """One aggregate column within a multi-aggregate bucketed query.

    ``key`` is the caller-stable output alias, ``aggregation`` selects the
    function, and ``column`` is the measure column (``None`` for ``count``).
    ``filter_sql`` is a pre-validated boolean fragment; see :class:`BaseAdapter`.
    """

    key: str
    aggregation: MetricAggregation
    column: str | None = None
    filter_sql: str | None = None


@dataclass(frozen=True)
class SchemaColumn:
    name: str
    data_type: str


@dataclass(frozen=True)
class SchemaTable:
    name: str
    columns: list[SchemaColumn]


@dataclass(frozen=True)
class FieldContractExpectation:
    field_name: str
    drift_type: str
    threshold: float
    enum_options: tuple[str, ...] = ()
    regex: str | None = None
    min_value: float | None = None
    max_value: float | None = None


@dataclass(frozen=True)
class FieldContractViolation:
    field_name: str
    drift_type: str
    bad_count: int
    total_count: int
    bad_rate: float
    threshold: float
    sample_value: str | None = None


#: The pattern a regex probe falls back to when it needs a control answer. One
#: literal character is valid in Python ``re``, in RE2 and in POSIX ARE alike, so
#: an engine refusing to compile THIS cannot be refusing a pattern — it is an
#: engine that cannot answer the question at all. See
#: :meth:`BaseAdapter.contract_regex_is_compilable`.
_CONTRACT_REGEX_CONTROL_PATTERN = "a"

#: Max expectations per field-contract query. Each projects three columns, and
#: PostgreSQL caps target lists at 1664 entries, so 256 keeps statements at 768
#: columns while covering normal configs in one scan. Every SQL engine chunks by
#: this same limit.
FIELD_CONTRACT_EXPECTATIONS_PER_QUERY = 256


def clamp_field_contract_threshold(threshold: float) -> float:
    """Clamp a field-contract threshold into ``[0, 1]``.

    Bad rates lie in ``[0, 1]``, so clamping cannot alter a verdict, but it
    ensures the reported violation carries the effective bound rather than an
    out-of-range stored value.
    """
    return max(0.0, min(1.0, float(threshold)))


def contract_bound_literal(value: float) -> str:
    """Render a finite range bound as a numeric literal every dialect parses.

    ``repr`` keeps the bound unrounded. It does not fix the comparison type:
    ``PostgresAdapter._out_of_range`` casts it. A non-finite value raises
    ``ValueError``, because GoogleSQL has no literal for it.
    """
    number = float(value)
    if not math.isfinite(number):
        msg = f"Contract bound must be a finite number, got {value!r}"
        raise ValueError(msg)
    return repr(number)


def field_contract_is_inert(expectation: FieldContractExpectation) -> bool:
    """Return True when no engine can evaluate ``expectation``.

    Empty enums, missing regexes, unbounded ranges, and unknown drift types are
    silently dropped. Non-finite bounds are logged and treated as inert because
    branch operations or legacy rows can bypass the save schema.
    """
    drift_type = expectation.drift_type
    if drift_type == "required_null_violation":
        # Pure NULL logic: no options, no pattern, no bounds and no rendering of
        # the value, so there is nothing an engine could fail to compile.
        return False
    if drift_type == "enum_violation":
        return not expectation.enum_options
    if drift_type == "regex_violation":
        return not expectation.regex
    if drift_type == "range_violation":
        bounds = (expectation.min_value, expectation.max_value)
        if all(bound is None for bound in bounds):
            return True
        if any(bound is not None and not math.isfinite(float(bound)) for bound in bounds):
            logger.warning(
                "Field contract skipped: %r has range bounds %r/%r, and a bound that is "
                "not a finite number is a comparison no warehouse can be asked to make. "
                "The other contracts in this scan still run.",
                expectation.field_name,
                *bounds,
            )
            return True
        return False
    return True


def field_contract_verdict(
    expectation: FieldContractExpectation,
    *,
    bad_count: int,
    total_count: int,
    sample_value: str | None,
) -> FieldContractViolation | None:
    """Judge one field-contract expectation from its counted rows.

    Single verdict rule for all adapters (see :class:`BaseAdapter`). Returning
    before division handles empty windows (``total_count == 0``) without needing
    per-dialect zero-division guards in SQL.
    """
    if total_count <= 0 or bad_count <= 0:
        return None
    threshold = clamp_field_contract_threshold(expectation.threshold)
    bad_rate = bad_count / total_count
    # Strict: a rate that exactly MEETS its threshold has not exceeded it.
    if bad_rate <= threshold:
        return None
    return FieldContractViolation(
        field_name=expectation.field_name,
        drift_type=expectation.drift_type,
        bad_count=bad_count,
        total_count=total_count,
        bad_rate=bad_rate,
        threshold=threshold,
        sample_value=sample_value,
    )


def is_breakdown_field_of(field: str, regular_columns: list[str], json_columns: list[str]) -> bool:
    """Return whether ``field`` can break down a scan over these columns.

    A scalar column must appear in ``regular_columns``. A property path
    (``<json_column>.<path>``) must name a column in ``json_columns``. Raises
    ``ValueError`` on invalid property path grammar.
    """
    prop = split_property_field(field)
    if prop is None:
        return field in regular_columns
    return prop[0] in json_columns


def rank_top_n_once(
    adapter: BaseAdapter, time_from: datetime, time_to: datetime
) -> AbstractContextManager[None]:
    """Enter ``adapter.top_n_ranking_window`` when ``adapter`` is a ``BaseAdapter``.

    Chunk loops in ``worker/tasks/metrics/`` use this helper so non-``BaseAdapter``
    test doubles get a no-op context manager.
    """
    if isinstance(adapter, BaseAdapter):
        return adapter.top_n_ranking_window(time_from, time_to)
    return nullcontext()


class BaseAdapter(abc.ABC):
    """Contract every warehouse adapter must satisfy (see ``core/adapters/registry.py``).

    Top-N breakdown folding (``values_limit``)
    ------------------------------------------
    * ``values_limit is None`` keeps all distinct values with ``is_other = 0``.
    * Otherwise the top ``values_limit - 1`` values survive and the rest fold
      into one ``'Other'`` row (``is_other = 1``), so ``values_limit`` bounds
      total series including ``'Other'``.
    * Values are ranked by row count descending, then by breakdown value
      ascending in code-point order. Aggregate methods rank by row count too, so
      a count series and an aggregate series over one column keep the same values.
    * The tie-break is required even though chunks share one ranking. A retry or
      a replay ranks the same window again, and without it equal counts at the
      cutoff can keep a different set and reshape the stored series.
    * Ranking spans the caller's whole collection window, not each chunk. A chunk
      loop must enter :meth:`top_n_ranking_window`: outside it, each call ranks
      over its own ``time_from`` and ``time_to``.
    * Inside that context each distinct pre-query runs once and every chunk
      reuses its surviving set. The cache key must hold everything the pre-query
      depends on, not only the window, or one column gets another's values.
    * In batched fact collection, each limited metric ranks over its own
      window so its surviving set does not depend on sibling metrics.
    * ``_is_other`` / ``is_other`` is integer ``1`` on the rollup row and ``0``
      elsewhere in every adapter, never a boolean.

    Conditional aggregates (``AggregateSpec.filter_sql``)
    -----------------------------------------------------
    ``worker/tasks/metrics/metric_collect.py`` skips NULL cells, so NULL leaves
    a gap in stored series rather than a zero.

    * A bucket with no row matching ``filter_sql`` returns NULL, matching
      separately filtered previews.
    * A bucket with matching rows returns a data point even when the aggregate
      is 0. Presence checks count matching rows (``countIf``, ``count(*) FILTER``,
      ``COUNTIF``) rather than testing the aggregate for 0, because
      ``count_distinct`` is 0 both when no rows matched and when all matched
      measures are NULL. Plain ``count`` equals the row count, so testing it
      for 0 is equivalent.
    * ``sum``, ``avg``, ``min``, and ``max`` over matched rows whose measure is
      all NULL return the engine's own aggregate result (NULL in SQL and
      ``None`` in ``InMemorySqlAdapter``). ``count_distinct`` returns 0.
    * Unconditional specs (``filter_sql is None``) bypass this gate.

    Field contracts (``validate_field_contracts``)
    ----------------------------------------------
    SQL adapters override this to count in the warehouse; the fallback counts
    sampled rows in Python.

    * Single scan per statement: expectations ride side by side over one
      ``FROM (base_query)``, chunked at
      ``FIELD_CONTRACT_EXPECTATIONS_PER_QUERY`` expectations per statement.
    * Warehouse counts, Python judges: each engine produces ``bad_count``,
      ``total_count``, and one ``sample_value``, and :func:`field_contract_verdict`
      applies ``total_count > 0``, ``bad_count > 0``, and
      ``bad_count / total_count > clamp(threshold, 0, 1)``.
    * Uncompilable expectations are inert, never fatal: they add no columns and
      never abort sibling expectations. :func:`field_contract_is_inert` covers
      cases shared by all engines, including non-finite range bounds (GoogleSQL
      has no infinity/NaN literal; PostgreSQL ``numeric`` orders NaN above all
      numbers; dropping one infinite bound would invert a ``+inf`` minimum).
    * SQL engines apply ``limit`` only to returned violation rows; the Python
      fallback samples ``limit`` rows so ``limit`` bounds evaluated rows too.

    Declared engine divergences in field contracts:

    * Regex dialects: ``schemas/field_definition`` screens patterns with Python
      ``re``/``regex``, while warehouses compile RE2 (ClickHouse, BigQuery),
      POSIX ARE (PostgreSQL), or their native regex engine.
      :meth:`contract_regex_is_compilable` probes the engine once per distinct
      pattern per adapter; refused patterns are skipped, logged, and recorded
      via :meth:`_skip_field_contract`. See ``PostgresAdapter`` for semantic
      differences on patterns that compile in all dialects.
    * BigQuery REPEATED (ARRAY) columns: GoogleSQL cannot cast an ARRAY to
      STRING, so enum, regex, and range contracts on REPEATED columns are
      skipped, logged, and recorded via :meth:`_skip_field_contract`.
      ``required_null_violation`` stays legal everywhere because it checks only
      NULLness.
    * PostgreSQL numeric domain: PostgreSQL compares range values in exact
      ``numeric`` instead of ``float8`` (whose input parser raises error 22003
      on overflow or underflow-to-zero). Exact comparison can differ from
      float64 near precision bounds (``'9007199254740993'`` vs
      ``max_value=9007199254740992.0``), on underflow (``'-1e-400'`` vs
      ``min_value=0.0``), or on strings exceeding ``postgres._FINITE_NUMBER_RE``
      (510 integer or 1275 fractional digits).
    """

    # Set only inside ``top_n_ranking_window``.
    _top_n_ranking_window: tuple[datetime, datetime] | None = None
    _top_n_ranking_cache: dict[object, object] | None = None

    # Class-level defaults: an adapter is built per task, and the unit tests
    # build one with ``object.__new__`` and seed only what they use.
    #: The data source's timeout in seconds; ``None`` waits forever.
    _timeout_seconds: float | None = None
    #: The columns ``get_columns`` read for the base query: the allowlist every
    #: identifier is held to. Empty means nothing was read yet, and holds none.
    _allowed_columns: set[str] = set()  # replaced per instance, never mutated
    #: Each of those columns' type as the warehouse reported it, for an engine
    #: whose SQL follows a column's declared type (bucket, window literal,
    #: nested shape). Empty means nothing was read yet.
    _column_types: dict[str, str] = {}  # replaced per instance, never mutated

    @classmethod
    def primed(cls, column_types: Mapping[str, str]) -> Self:
        """Build a connectionless instance seeded with ``column_types``.

        Used by ``multi_aggregate_sql`` to compile statements without connecting.
        ``__init__`` does not run, so execution methods cannot be called on it.
        """
        adapter = object.__new__(cls)
        adapter._allowed_columns = set(column_types)
        adapter._column_types = dict(column_types)
        return adapter

    def _query_deadline(self, cap: float | None = None) -> float | None:
        """How long this adapter may wait for one statement, in seconds (None = forever).

        ``cap`` is an additional per-call ceiling (catalog introspection uses
        one), never a floor: a data source that configures a *shorter*
        ``timeout_seconds`` than the cap still gets the shorter deadline.
        """
        timeout = self._timeout_seconds
        if timeout is not None and timeout <= 0:
            timeout = None
        if timeout is None:
            return cap
        if cap is None:
            return timeout
        return min(timeout, cap)

    def _validate_column(self, column: str) -> str:
        """``column``, if it is a plain identifier the introspected result holds."""
        return validate_identifier_column(column, self._allowed_columns)

    @contextmanager
    def top_n_ranking_window(self, time_from: datetime, time_to: datetime) -> Iterator[None]:
        """Rank every top-N pre-query over ``[time_from, time_to)``, once.

        Wraps a chunk loop so every chunk folds the same values into ``'Other'``
        (see :class:`BaseAdapter`). Nested blocks switch the window while keeping
        the outermost cache, which is safe because the window is in the cache key.
        """
        previous = (self._top_n_ranking_window, self._top_n_ranking_cache)
        self._top_n_ranking_window = (time_from, time_to)
        if self._top_n_ranking_cache is None:
            self._top_n_ranking_cache = {}
        try:
            yield
        finally:
            self._top_n_ranking_window, self._top_n_ranking_cache = previous

    def _ranking_window(self, time_from: datetime, time_to: datetime) -> tuple[datetime, datetime]:
        """The window a top-N pre-query ranks over: the caller's, else the call's."""
        return self._top_n_ranking_window or (time_from, time_to)

    def _ranked_once[RankT](self, key: object, rank: Callable[[], RankT]) -> RankT:
        """Run ``rank`` once per ``key`` inside ``top_n_ranking_window``.

        Outside the context there is nothing to share, so ``rank`` simply runs.
        """
        cache = self._top_n_ranking_cache
        if cache is None:
            return rank()
        if key not in cache:
            cache[key] = rank()
        return cache[key]  # type: ignore[return-value]

    def _top_breakdown_values_multi(
        self,
        base_query: str,
        time_column: str,
        breakdown_columns: list[str],
        time_from: datetime,
        time_to: datetime,
        limit: int,
    ) -> dict[str, list[str]]:
        """Return surviving top-N values per column over the active ranking window.

        Resolves the window from :meth:`top_n_ranking_window` when active and
        caches :meth:`_query_top_breakdown_values_multi` per distinct pre-query.
        """
        rank_from, rank_to = self._ranking_window(time_from, time_to)
        key = (
            "top_breakdown_values",
            base_query,
            time_column,
            tuple(breakdown_columns),
            limit,
            rank_from,
            rank_to,
        )
        ranked = self._ranked_once(
            key,
            lambda: self._query_top_breakdown_values_multi(
                base_query, time_column, breakdown_columns, rank_from, rank_to, limit
            ),
        )
        return {column: list(values) for column, values in ranked.items()}

    def _query_top_breakdown_values_multi(
        self,
        base_query: str,
        time_column: str,
        breakdown_columns: list[str],
        time_from: datetime,
        time_to: datetime,
        limit: int,
    ) -> dict[str, list[str]]:
        """The engine's top-N pre-query over exactly ``[time_from, time_to)``."""
        raise NotImplementedError

    @abc.abstractmethod
    def test_connection(self) -> bool: ...

    @abc.abstractmethod
    def get_columns(self, base_query: str) -> list[ColumnInfo]: ...

    @abc.abstractmethod
    def get_schema_tables(self) -> list[SchemaTable]:
        """List tables and ordered columns in the configured database, schema, or dataset.

        Bounded, read-only catalog scan for SQL editor autocomplete; takes no
        user-supplied input.
        """
        ...

    @abc.abstractmethod
    def get_preview_rows(
        self,
        base_query: str,
        limit: int = 10,
        *,
        time_column: str | None = None,
        time_from: datetime | None = None,
        time_to: datetime | None = None,
    ) -> tuple[list[str], list[tuple[object, ...]]]: ...

    #: Whether :meth:`json_string_source` is implemented.
    supports_json_string_columns: bool = False

    def json_string_source(self, base_query: str, columns: list[str]) -> str:
        """Wrap ``base_query`` so string ``columns`` are parsed as native JSON.

        Text that is not a JSON object must not fail the query: it must read as
        an empty or NULL document. Callers go through ``core.json_string_columns``,
        which checks column types first and caches the result per adapter.
        """
        raise WarehouseCapabilityError(JSON_STRING_UNSUPPORTED)

    #: Whether ``get_json_path_samples`` returns JSON text (``'"42"'`` for a string,
    #: ``'42'`` for a number) instead of decoded values. The fallback below returns
    #: decoded values. Type inference must decode only JSON text: decoding twice
    #: turns the string ``"123"`` into a number.
    json_path_samples_are_text: bool = False

    def get_json_path_samples(
        self,
        base_query: str,
        json_columns: list[str],
        *,
        time_column: str | None = None,
        time_from: datetime | None = None,
        time_to: datetime | None = None,
        path_limit: int = 1000,
        sample_limit: int = 3,
        sample_row_limit: int = 1000,
        include_objects: bool = False,
    ) -> dict[str, dict[str, list[object]]]:
        """Fallback JSON path discovery by sampling rows and flattening locally.

        Returns leaf paths by default. When ``include_objects`` is true, also
        includes each non-empty nested object at its own path so object
        sub-schemas can be inferred.
        """
        if not json_columns or path_limit <= 0 or sample_limit <= 0 or sample_row_limit <= 0:
            return {column: {} for column in json_columns}

        column_names, rows = self.get_preview_rows(
            base_query,
            limit=sample_row_limit,
            time_column=time_column,
            time_from=time_from,
            time_to=time_to,
        )
        index_by_name = {name: index for index, name in enumerate(column_names)}
        samples_by_column: dict[str, dict[str, list[object]]] = {
            column: {} for column in json_columns
        }
        seen_by_column: dict[str, dict[str, set[str]]] = {column: {} for column in json_columns}

        for row in rows:
            for column in json_columns:
                index = index_by_name.get(column)
                if index is None or index >= len(row):
                    continue
                parsed_value = decode_json_path_value(row[index])
                for path, raw_value in flatten_json_paths(
                    parsed_value, include_objects=include_objects
                ):
                    column_samples = samples_by_column.setdefault(column, {})
                    if path not in column_samples and len(column_samples) >= path_limit:
                        continue
                    seen = seen_by_column.setdefault(column, {}).setdefault(path, set())
                    sample_text = format_json_path_value(raw_value)
                    if sample_text in seen or len(seen) >= sample_limit:
                        continue
                    seen.add(sample_text)
                    column_samples.setdefault(path, []).append(raw_value)

        return samples_by_column

    #: Per-instance memo for :meth:`contract_regex_is_compilable`, created lazily.
    #: Kept ``None`` at class level because ``object.__new__`` skips ``__init__``
    #: and a class-level dict would leak across connections and server versions.
    _contract_regex_support: dict[str, bool] | None = None

    def contract_regex_is_compilable(self, pattern: str) -> bool:
        """Return whether this engine's regex library compiles ``pattern``.

        Memoizes the answer per adapter. On error, probes ``'a'`` to separate a
        refused pattern from a failed connection. A failed connection returns True
        uncached, so a brief outage does not retire a working contract.
        """
        cache = self._contract_regex_support
        if cache is None:
            cache = {}
            self._contract_regex_support = cache
        remembered = cache.get(pattern)
        if remembered is not None:
            return remembered

        engine = type(self).__name__
        try:
            self._probe_contract_regex(pattern)
        except Exception:
            try:
                self._probe_contract_regex(_CONTRACT_REGEX_CONTROL_PATTERN)
            except Exception:
                logger.warning(
                    "%s could not probe the contract pattern %r, so it is left in this "
                    "scan unjudged: the probe itself failed, which says nothing about "
                    "the pattern.",
                    engine,
                    pattern,
                    exc_info=True,
                )
                return True
            # Logged with the engine's own message: "invalid perl operator: (?!"
            # names the construct, which is the only thing that tells an operator
            # what to change. Nothing else reports this — the contract simply
            # stops being checked on this engine — so it is a warning and it
            # carries the pattern.
            logger.warning(
                "Field contract skipped: %s cannot compile the pattern %r, so its "
                "regex contract is not evaluated here. The other contracts in this "
                "scan still run.",
                engine,
                pattern,
                exc_info=True,
            )
            cache[pattern] = False
            return False
        cache[pattern] = True
        return True

    #: Expectations this adapter declined to evaluate since the caller last
    #: asked, in the order it declined them. ``None`` at class level for the same
    #: reason as ``_contract_regex_support``: a dict or list declared here would
    #: be shared by every instance, and an adapter built with ``object.__new__``
    #: never runs an ``__init__`` that could create it.
    _skipped_field_contracts: list[FieldContractExpectation] | None = None

    def _skip_field_contract(self, expectation: FieldContractExpectation) -> None:
        """Record one expectation dropped unevaluated so the caller can report it.

        Used for engine refusals, non-finite bounds, unrenderable columns, and
        missing columns. Empty configuration states (empty enum, missing regex,
        unbounded range) are not recorded.
        """
        skipped = self._skipped_field_contracts
        if skipped is None:
            skipped = []
            self._skipped_field_contracts = skipped
        skipped.append(expectation)

    def _field_contract_is_inert(self, expectation: FieldContractExpectation) -> bool:
        """:func:`field_contract_is_inert`, recording the one inert case that is a skip.

        A range bound that is not a finite number is the only shared inert case
        that is not a configuration state (see that function), so it is the only
        one :meth:`_skip_field_contract` hears about.
        """
        if not field_contract_is_inert(expectation):
            return False
        if expectation.drift_type == "range_violation" and any(
            bound is not None and not math.isfinite(float(bound))
            for bound in (expectation.min_value, expectation.max_value)
        ):
            self._skip_field_contract(expectation)
        return True

    def _contract_operand(
        self, expectation: FieldContractExpectation, render: Callable[[str], str]
    ) -> str | None:
        """Render ``expectation.field_name``, or return ``None`` for an unextractable property.

        A ``ValueError`` on a property path (``<json_column>.<path>``) skips and
        records only this expectation instead of aborting the whole statement.
        Scalar column errors still propagate.
        """
        try:
            return render(expectation.field_name)
        except ValueError:
            if split_property_field(expectation.field_name) is None:
                raise
            logger.warning(
                "Field contract skipped: %s cannot extract the property %r, so its %s "
                "contract is not evaluated here. The other contracts in this scan still run.",
                type(self).__name__,
                expectation.field_name,
                expectation.drift_type,
                exc_info=True,
            )
            self._skip_field_contract(expectation)
            return None

    def take_skipped_field_contracts(self) -> list[FieldContractExpectation]:
        """Return and clear expectations skipped since the last call.

        ``worker/tasks/metrics/schema_drift`` drains this after each check, so the
        run summary reports ``contract_expectations_skipped`` separately from
        whole-group ``contract_checks_failed``.
        """
        skipped = self._skipped_field_contracts or []
        self._skipped_field_contracts = None
        return skipped

    def _probe_contract_regex(self, pattern: str) -> None:
        """Ask this engine to compile ``pattern`` and raise if it refuses.

        The default compiles with ``core.safe_regex`` for the Python fallback.
        SQL adapters override this with a table-less query using the same regex
        function as their contract SQL.
        """
        safe_regex.compile_pattern(pattern)

    def validate_field_contracts(  # noqa: C901
        self,
        base_query: str,
        expectations: list[FieldContractExpectation],
        *,
        time_column: str | None = None,
        time_from: datetime | None = None,
        time_to: datetime | None = None,
        group_column: str | None = None,
        group_value: str | None = None,
        limit: int = 50000,
    ) -> list[FieldContractViolation]:
        """Fallback field-contract validation over ``limit`` sampled rows.

        SQL adapters override this with warehouse-side aggregates. Unlike SQL
        overrides, ``limit`` bounds evaluated rows here. Shares inert-check and
        :func:`field_contract_verdict` logic with all native adapters.
        """
        if not expectations:
            return []

        column_names, rows = self.get_preview_rows(
            base_query,
            limit=limit,
            time_column=time_column,
            time_from=time_from,
            time_to=time_to,
        )
        index_by_name = {name: index for index, name in enumerate(column_names)}
        group_index = index_by_name.get(group_column) if group_column else None
        if group_column and group_index is None:
            msg = f"Group column {group_column!r} not found in query result"
            raise ValueError(msg)

        violations: list[FieldContractViolation] = []
        for expectation in expectations:
            if self._field_contract_is_inert(expectation):
                continue
            # A property (``<json_column>.<path>``) is read out of its column's
            # document row by row: absent or JSON null is NULL, like the SQL
            # adapters' extraction.
            prop = split_property_field(expectation.field_name)
            field_index = index_by_name.get(expectation.field_name if prop is None else prop[0])
            if field_index is None:
                self._skip_field_contract(expectation)
                continue
            bad_count = 0
            total_count = 0
            sample_value: str | None = None
            pattern: regex.Pattern[str] | None = None
            guard = safe_regex.PatternGuard()
            gave_up = False
            if expectation.drift_type == "regex_violation":
                # The assert narrows the type; a pattern-less regex is inert above.
                assert expectation.regex is not None
                # Probe ``self``'s engine so an uncompilable pattern skips only
                # this expectation. Note that calling this method unbound on a
                # SQL adapter probes the SQL server while still matching in
                # Python, so server-refused patterns are skipped on both sides.
                if not self.contract_regex_is_compilable(expectation.regex):
                    self._skip_field_contract(expectation)
                    continue
                try:
                    pattern = safe_regex.compile_pattern(expectation.regex)
                except safe_regex.PatternError:
                    self._skip_field_contract(expectation)
                    continue

            for row in rows:
                if group_index is not None:
                    raw_group = row[group_index]
                    if ("" if raw_group is None else str(raw_group)) != group_value:
                        continue

                raw_value = row[field_index]
                if prop is not None:
                    raw_value = json_scalar_text(extract_json_path(raw_value, prop[1]))
                is_bad = False
                if expectation.drift_type == "required_null_violation":
                    total_count += 1
                    is_bad = raw_value is None
                else:
                    if raw_value is None:
                        continue
                    total_count += 1
                    text = str(raw_value)
                    if expectation.drift_type == "enum_violation":
                        is_bad = text not in expectation.enum_options
                    elif expectation.drift_type == "regex_violation" and pattern is not None:
                        found = guard.search(pattern, text)
                        if found is None:
                            gave_up = True
                            break
                        is_bad = not found
                    elif expectation.drift_type == "range_violation":
                        try:
                            numeric = float(text)
                        except _NUMERIC_PARSE_ERRORS:
                            is_bad = True
                        else:
                            is_bad = (
                                expectation.min_value is not None
                                and numeric < expectation.min_value
                            ) or (
                                expectation.max_value is not None
                                and numeric > expectation.max_value
                            )

                if is_bad:
                    bad_count += 1
                    if sample_value is None:
                        sample_value = "<NULL>" if raw_value is None else str(raw_value)

            if gave_up:
                # A pattern that backtracks past its time on these rows cannot
                # judge them; it drops like a pattern this engine refuses, and the
                # rest of the scan goes on.
                logger.warning(
                    "%s gave up on the contract pattern %r for %r: it took too long "
                    "to evaluate, so the expectation is skipped in this scan.",
                    type(self).__name__,
                    expectation.regex,
                    expectation.field_name,
                )
                self._skip_field_contract(expectation)
                continue

            violation = field_contract_verdict(
                expectation,
                bad_count=bad_count,
                total_count=total_count,
                sample_value=sample_value,
            )
            if violation is not None:
                violations.append(violation)

        return violations

    @abc.abstractmethod
    def get_full_breakdown(
        self,
        base_query: str,
        regular_columns: list[str],
        json_columns: list[str],
        json_value_paths: dict[str, list[str]] | None = None,
        time_column: str | None = None,
        time_from: datetime | None = None,
        time_to: datetime | None = None,
        limit: int = 50000,
    ) -> tuple[list[str], list[str], list[str], list[tuple[object, ...]]]:
        """Return grouped counts across regular columns, JSON path arrays, and kept JSON values.

        Returns ``(regular_col_names, json_col_names, json_value_names, rows)``
        ordered by count descending, capped at ``limit``. Row layout:
        ``(reg_val1, ..., json_paths_array1, ..., keep_json_value1, ..., count)``.
        """
        ...

    @abc.abstractmethod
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
        """Return time-bucketed grouped counts across regular columns and kept JSON values.

        Returns ``(column_names, json_value_names, rows)`` ordered by ``_bucket``,
        capped at ``limit``. Row layout:
        ``(_bucket, col1_val, ..., keep_json_value1, ..., count)``.
        """
        ...

    @abc.abstractmethod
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
        """Time-bucketed counts for multiple independent breakdown columns.

        ``values_limit`` folds each column's tail into ``'Other'`` per
        :class:`BaseAdapter`. Returns ``(column_names, json_value_names, rows)``
        with ``(_bucket, _breakdown_column, _breakdown_value, _is_other, ..., count)``.
        """
        ...

    @abc.abstractmethod
    def get_time_bucketed_multi_aggregate(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        specs: list[AggregateSpec],
        time_from: datetime,
        time_to: datetime,
        *,
        limit: int = 100000,
    ) -> tuple[list[str], list[tuple[object, ...]]]:
        """Compute multiple bucketed aggregates in one scan over ``base_query``.

        Measure columns are allowlisted; ``filter_sql`` is a pre-validated
        boolean fragment with no bound params. Returns ``(["bucket", ...], rows)``.
        Use ``_``-prefixed keys so ClickHouse aliases never shadow source columns.
        """
        ...

    def build_time_bucketed_multi_aggregate_sql(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        specs: list[AggregateSpec],
        time_from: datetime,
        time_to: datetime,
        *,
        limit: int = 100000,
    ) -> tuple[list[str], str]:
        """Build the primary multi-aggregate SQL without executing it.

        SQL adapters override this using the same builder as
        :meth:`get_time_bucketed_multi_aggregate`. Non-SQL adapters keep this
        ``NotImplementedError``.
        """
        del base_query, time_column, interval, specs, time_from, time_to, limit
        raise NotImplementedError("Adapter does not generate warehouse SQL")

    @abc.abstractmethod
    def get_time_bucketed_multi_aggregate_breakdown(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        breakdown_column: str,
        specs: list[AggregateSpec],
        time_from: datetime,
        time_to: datetime,
        *,
        values_limit: int | None = None,
        limit: int = 100000,
    ) -> tuple[list[str], list[tuple[object, ...]]]:
        """Compute bucketed aggregates grouped by one breakdown column in one scan.

        Groups only by the folded expression, never the raw column, so ``'Other'``
        stays one row per bucket and NULL merges with ``''``. Returns
        ``(["bucket", "breakdown_value", "is_other", spec1.key, ...], rows)``.
        """
        ...

    @abc.abstractmethod
    def close(self) -> None: ...
