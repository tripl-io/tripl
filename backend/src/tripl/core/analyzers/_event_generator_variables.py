"""Variable detection, creation, and context recording for event generation."""

from __future__ import annotations

import copy
import logging
import re
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tripl.core.name_template import VARIABLE_TOKEN_PATTERN
from tripl.models.domain_enums import Sensitivity
from tripl.models.event import Event
from tripl.models.field_definition import FieldDefinition
from tripl.models.variable import Variable
from tripl.models.variable_value import VariableValue, VariableValueKind

logger = logging.getLogger(__name__)

VARIABLE_VALUE_SAMPLE_LIMIT = 20

# The description every scan-created variable carries, and the only provenance
# marker the model has — ``Variable`` has no ``created_by``, no ``origin`` and no
# timestamps. Named here, at its single write site in ``ensure_variable``, so
# ``core.variable_retirement`` can import the exact string it has to match
# instead of keeping a second copy. A user who edits this description has taken
# ownership of the row, which is exactly what retirement reads it for.
SCAN_PROVENANCE_DESCRIPTION = "Auto-detected variable from data source scan"

# One ``${token}`` grammar for the whole codebase, declared beside the ``{key}``
# one it is deliberately NOT (``core.name_template``).
_TOKEN_PATTERN = VARIABLE_TOKEN_PATTERN

# ``(variable_id, event_id, field_definition_id)``: the identity of one context.
VariableContextKey = tuple[uuid.UUID, uuid.UUID, uuid.UUID]


@dataclass
class ContextFacts:
    """What was observed for one variable in one event field.

    The same shape whether it is a stored ``VariableValue`` row or an
    observation of the current run.
    """

    source_column: str
    value_kind: str
    observed_count: int
    values: list[str]
    presence_rate: float | None = None
    # Set by ``authored_token_observations``: the kind both sides of a
    # value-drift comparison are canonicalized to.
    canonical_kind: str | None = None

    @classmethod
    def of_row(cls, row: VariableValue) -> ContextFacts:
        return cls(
            source_column=row.source_column,
            value_kind=row.value_kind,
            observed_count=row.observed_count,
            values=list(row.values or []),
            presence_rate=row.presence_rate,
        )

    def write_to(self, row: VariableValue) -> None:
        row.source_column = self.source_column
        row.value_kind = self.value_kind
        row.observed_count = self.observed_count
        row.values = list(self.values)
        row.presence_rate = self.presence_rate

    def fold(
        self, other: ContextFacts, *, cardinality_threshold: int, rescan: bool = False
    ) -> ContextFacts:
        """This context with ``other``'s observations added.

        The union is counted before it is trimmed: ``values`` is what can be
        shown, ``observed_count`` how many distinct values were seen. A ``low``
        context promises the reader every value, so it is demoted past the
        cardinality threshold, never at the sample cap.

        ``rescan``: ``other`` is one run's window onto this stored context, not
        a second context. A sampled JSON path always reads ``high``, so its kind
        does not demote a stored enumeration; a window that saw no value changes
        neither the list nor the kind; and a rate it measured replaces the old.
        """
        merged = sample_variable_values(
            [*self.values, *other.values],
            # ``low`` means "no cap" here.
            VariableValueKind.low.value,
        )
        high = VariableValueKind.high.value
        if rescan and self.values and not other.values:
            is_high = self.value_kind == high
        else:
            is_high = (
                len(merged) > cardinality_threshold
                or self.value_kind == high
                or (other.value_kind == high and not (rescan and self.values))
            )
        value_kind = high if is_high else VariableValueKind.low.value
        rates = [rate for rate in (self.presence_rate, other.presence_rate) if rate is not None]
        return ContextFacts(
            source_column=self.source_column,
            value_kind=value_kind,
            observed_count=max(self.observed_count, other.observed_count, len(merged)),
            values=sample_variable_values(merged, value_kind),
            # The row counts behind two rates are gone, so two contexts keep the
            # higher one: the path was carried at least that often.
            presence_rate=(rates[-1] if rescan else max(rates)) if rates else None,
        )


PendingVariableContexts = dict[VariableContextKey, ContextFacts]


class VariableIndex:
    """Token → Variable lookup across ``name``, ``source_name`` and ``bindings``.

    Built once per generation run so scans adopt manually-created variables
    (matched through user-editable bindings) instead of creating dotted-path
    duplicates. When two variables claim the same token, the first by ``name``
    ordering wins — adoption stays deterministic across runs.
    """

    def __init__(self, variables: Sequence[Variable] = ()) -> None:
        self._by_token: dict[str, Variable] = {}
        # Excluded ids are accumulated here rather than read back off
        # ``_by_token``, because the two answer different questions and only this
        # one is about variables: the map holds the WINNER of each token, so a
        # variable whose every token an earlier-sorted sibling already claimed is
        # absent from its values entirely. See ``excluded_ids``.
        self._excluded_ids: set[uuid.UUID] = set()
        for variable in sorted(variables, key=lambda v: v.name):
            self.add(variable)

    @staticmethod
    def _unique(values: Iterable[str | None]) -> list[str]:
        seen: set[str] = set()
        unique: list[str] = []
        for value in values:
            if value and value not in seen:
                seen.add(value)
                unique.append(value)
        return unique

    @staticmethod
    def tokens_of(variable: Variable) -> list[str]:
        """Which tokens NAME this variable, most likely first.

        The display name leads because that is what a field value carries once
        the scan has normalized its tokens.
        """
        return VariableIndex._unique(
            [variable.name, variable.source_name, *(variable.bindings or [])]
        )

    @staticmethod
    def source_tokens_of(variable: Variable) -> list[str]:
        """Where this variable's value LIVES in the warehouse, most authoritative first.

        The mirror of :meth:`tokens_of`, and the order is inverted on purpose.
        ``tokens_of`` answers "which token names this variable", so it leads with
        the editable display name; this answers "which warehouse column or JSON
        path holds it", so it leads with ``source_name``, the identity the scan
        wrote. Since ``derive_display_name`` began shortening scan-created names
        (``property.Aalter`` -> ``aalter``), the two answers differ for most
        variables, and code that needs the second must not reach for the first.
        Same three fields and the same dedup as ``tokens_of`` -- only the
        precedence changes, which is what keeps the pair consistent.
        """
        return VariableIndex._unique(
            [variable.source_name, *(variable.bindings or []), variable.name]
        )

    def add(self, variable: Variable) -> None:
        for token in self.tokens_of(variable):
            self._by_token.setdefault(token, variable)
        # Recorded whether or not the variable won a single token: it is in the
        # index, so this run has seen it, and that is the whole test.
        if variable.excluded_from_scans:
            self._excluded_ids.add(variable.id)

    def resolve(self, token: str) -> Variable | None:
        return self._by_token.get(token)

    def variables(self) -> list[Variable]:
        """Every variable some token resolves to, once each."""
        return list({id(variable): variable for variable in self._by_token.values()}.values())

    def excluded_ids(self) -> set[uuid.UUID]:
        """Ids of the variables this run must not observe.

        Every scan-side WRITER already skips these one at a time — creation,
        normalization, context recording — so the set is what a scan-side
        DELETER needs: no run can re-record a row it takes from an excluded
        variable. Read by ``sync_variable_contexts``, which
        decides per row rather than per token and so cannot ask ``resolve``.

        EVERY excluded variable the index was built from, not the excluded
        subset of the token winners. Those differ whenever an earlier-sorted
        sibling already claims every token an excluded variable names — a live
        variable bound to the excluded one's display name is enough, and the API
        accepts that binding because ``_check_binding_conflicts`` compares
        against other variables' ``bindings`` and ``source_name`` and never
        their ``name``. Reading the winners left such a variable out of the set,
        and the deleter then took its rows on the next rewrite of their
        ``(event, field)`` — the permanent, silent loss the set exists to
        prevent, reappearing for exactly the variables hardest to notice.
        Being shadowed is a fact about which variable answers a
        token; it says nothing about whether a stored row can be restated, and
        it cannot, because ``resolve`` hands ``record_variable_contexts`` the
        shadowing sibling instead.
        """
        return set(self._excluded_ids)

    def __len__(self) -> int:
        # Callers gate work on ``if index and ...`` meaning "there are variables
        # to match". A bare object is always truthy, so this has to exist for
        # that reading to survive the index replacing a plain dict.
        return len(self._by_token)


def build_variable_index(
    session: Session,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
) -> VariableIndex:
    query = select(Variable).where(Variable.project_id == project_id)
    if branch_id is not None:
        query = query.where(Variable.branch_id == branch_id)
    return VariableIndex(session.execute(query).scalars().all())


def normalize_variable_tokens(value: str, index: VariableIndex) -> str:
    """Rewrite raw ``${path}`` tokens to the bound variable's display name.

    Deterministic and idempotent: a display name resolves back to its own
    variable, so re-running the scan leaves already-normalized values as-is.
    """
    if "${" not in value:
        return value

    def _replace(match: re.Match[str]) -> str:
        token = match.group(1)
        variable = index.resolve(token)
        if variable is None or variable.excluded_from_scans or variable.name == token:
            return match.group(0)
        return f"${{{variable.name}}}"

    return _TOKEN_PATTERN.sub(_replace, value)


@dataclass(frozen=True)
class VariableObservation:
    name: str
    source_column: str
    value_kind: str
    observed_count: int
    values: list[str]


def sample_variable_values(values: Sequence[str], value_kind: str) -> list[str]:
    seen: set[str] = set()
    unique_values: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        unique_values.append(value)
    if value_kind == VariableValueKind.low.value:
        return unique_values
    return unique_values[:VARIABLE_VALUE_SAMPLE_LIMIT]


def variable_observations(col_meta: dict[str, dict[str, Any]]) -> list[VariableObservation]:
    observations: list[VariableObservation] = []
    for meta in col_meta.values():
        observations.extend(meta.get("variable_observations") or [])
    return observations


def sync_variable_contexts(
    session: Session,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
    contexts: PendingVariableContexts,
    rewritten_fields: Collection[tuple[uuid.UUID, uuid.UUID]],
    excluded_variable_ids: Collection[uuid.UUID],
    cardinality_threshold: int,
) -> int:
    """Bring the stored contexts in line with what this run observed.

    A stored row the run observed again is folded with the observation and
    updated in place; ``contexts`` then holds the folded facts, which the drift
    detectors read. A row the run did not restate is deleted only when its
    ``(event, field)`` value was rewritten: the value may no longer name the
    variable. Any other row is left alone.

    A row of an excluded variable outlives a rewrite. The run may not observe
    that variable, so it could never write the row back, and excluding one is
    itself what rewrites the field (its token stops being normalized).

    A first observation is not held back from the drift detector: a variable
    with a documented list reports the whole backlog as novel, which is what
    documenting a list asks for.

    Returns how many rows were left holding a non-empty values list that is new
    or changed; the scan publishes the sum as ``variable_values_written``.
    """
    # Two single-column INs, not one composite: a composite sends a bind
    # parameter per key part, and a large scan's keys would pass PostgreSQL's
    # 65535-parameter limit. The exact match runs below.
    event_ids = {key[1] for key in contexts} | {event_id for event_id, _ in rewritten_fields}
    field_ids = {key[2] for key in contexts} | {field_id for _, field_id in rewritten_fields}
    if not event_ids:
        return 0
    query = select(VariableValue).where(
        VariableValue.project_id == project_id,
        VariableValue.event_id.in_(event_ids),
        VariableValue.field_definition_id.in_(field_ids),
    )
    if branch_id is not None:
        query = query.where(VariableValue.branch_id == branch_id)

    written = 0
    stored_keys: set[VariableContextKey] = set()
    stale_ids: list[uuid.UUID] = []
    for row in session.execute(query).scalars():
        key = (row.variable_id, row.event_id, row.field_definition_id)
        observed = contexts.get(key)
        if observed is None:
            if key[1:] in rewritten_fields and row.variable_id not in excluded_variable_ids:
                stale_ids.append(row.id)
            continue
        stored_keys.add(key)
        stored = ContextFacts.of_row(row)
        folded = stored.fold(observed, cardinality_threshold=cardinality_threshold, rescan=True)
        folded.source_column = observed.source_column
        contexts[key] = folded
        folded.write_to(row)
        if folded.values and folded.values != stored.values:
            written += 1
    if stale_ids:
        session.execute(delete(VariableValue).where(VariableValue.id.in_(stale_ids)))

    for key, facts in contexts.items():
        if key in stored_keys:
            continue
        variable_id, event_id, field_definition_id = key
        row = VariableValue(
            id=uuid.uuid4(),
            project_id=project_id,
            variable_id=variable_id,
            event_id=event_id,
            field_definition_id=field_definition_id,
        )
        if branch_id is not None:
            row.branch_id = branch_id
        facts.write_to(row)
        session.add(row)
        if facts.values:
            written += 1
    return written


def record_variable_contexts(
    contexts: PendingVariableContexts,
    *,
    event: Event,
    field_values: Sequence[tuple[uuid.UUID, str, str]],
    col_meta: dict[str, dict[str, Any]],
    index: VariableIndex,
    presence: Mapping[str, float] | None = None,
) -> None:
    """Record one planned row's observations against ``event``.

    ``presence`` (raw token -> rate) is ``fold_json_properties``' measure of
    how often this row's identity carried each JSON path; a path it could not
    measure is absent.
    """
    presence = presence or {}
    for field_definition_id, col_name, value in field_values:
        observations: list[VariableObservation] = (
            col_meta.get(col_name, {}).get("variable_observations") or []
        )
        if not observations:
            continue
        for observation in observations:
            variable = index.resolve(observation.name)
            if variable is None or variable.excluded_from_scans:
                continue
            # Match the stored value by ANY of the variable's tokens: a
            # hand-authored ${variant} attributes to an observation named
            # page_data.extra.variant through the variable's binding.
            tokens = VariableIndex.tokens_of(variable)
            if not any(f"${{{token}}}" in value for token in tokens):
                continue
            key = (variable.id, event.id, field_definition_id)
            existing = contexts.get(key)
            if existing is None:
                contexts[key] = ContextFacts(
                    source_column=observation.source_column,
                    value_kind=observation.value_kind,
                    observed_count=observation.observed_count,
                    values=list(observation.values),
                    presence_rate=presence.get(observation.name),
                )
                continue

            existing.observed_count = max(existing.observed_count, observation.observed_count)
            if observation.value_kind == VariableValueKind.high.value:
                existing.value_kind = VariableValueKind.high.value
            existing.values = sample_variable_values(
                [*existing.values, *observation.values], existing.value_kind
            )


def authored_token_observations(
    *,
    events: Iterable[Event],
    observed_fields: Mapping[uuid.UUID, Mapping[uuid.UUID, tuple[str, str]]],
    values_seen: Mapping[tuple[str, str], Mapping[str, int | None]],
    index: VariableIndex,
    cardinality_threshold: int,
    field_definitions: Mapping[uuid.UUID, FieldDefinition],
) -> PendingVariableContexts:
    """What the scan saw behind each field an author wrote as ``${variable}``.

    ``record_variable_contexts`` only hears about a variable through the
    column's ``variable_observations``, which the planner produces for a
    high-cardinality column or a JSON path. A low-cardinality column gets its
    literal value instead, so an event whose author wrote ``${product_id}`` on
    a column carrying three products was never checked against the variable's
    documented list: the contract existed and nothing read it. The author's
    token is the statement that the field carries that variable, so the raw
    values this run tallied for the (event, column) are its observations.

    The result feeds value-drift detection ONLY. It is not written as
    ``VariableValue`` contexts: those are the variable detector's record, and a
    curated context hanging off an authored value must keep exactly the values
    it was given. The run's field
    observations already carry the per-field distribution.

    Only a value that is EXACTLY one token counts — ``promo_${product_id}``
    does not say which part of the observed text is the variable. Above the
    cardinality threshold the plan carries the planner's template, not the raw
    values, so there is nothing here to read; that column's evidence stays the
    planner's variable observations.

    A field marked sensitive (anything but ``none``) is skipped: the drift row
    stores the novel values themselves and an alert quotes them, and a field
    someone flagged as PII or a secret must not have its raw values copied out
    to either. Each context carries ``canonical_kind`` — the field's type when
    it is ``number`` or ``boolean``, else the variable's — because the scan formats a warehouse
    value as Python prints it (``True``, ``10.00``) while an author documents
    ``true`` or ``10``; the drift detector compares both sides in that kind's
    canonical spelling (``canonical_value``).
    """
    observations: PendingVariableContexts = {}
    for event in events:
        fields = observed_fields.get(event.id)
        if not fields:
            continue
        for field_value in event.field_values:
            if not field_value.is_authored:
                continue
            seen_key = fields.get(field_value.field_definition_id)
            if seen_key is None:
                continue
            field_definition = field_definitions.get(field_value.field_definition_id)
            if field_definition is None or field_definition.sensitivity != Sensitivity.none:
                continue
            match = _TOKEN_PATTERN.fullmatch(field_value.value or "")
            if match is None:
                continue
            variable = index.resolve(match.group(1))
            if variable is None or variable.excluded_from_scans:
                continue
            counts = values_seen.get(seen_key) or {}
            # A templated value is the planner's own token for a column it
            # judged high-cardinality, which the planner's observations cover.
            observed = sorted(
                (value for value in counts if value and _TOKEN_PATTERN.search(value) is None),
                key=lambda value: (-(counts[value] or 0), value),
            )
            if not observed:
                continue
            value_kind = (
                VariableValueKind.low.value
                if len(observed) <= cardinality_threshold
                else VariableValueKind.high.value
            )
            kinds = (field_definition.field_type, variable.variable_type)
            observations[(variable.id, event.id, field_value.field_definition_id)] = ContextFacts(
                source_column=seen_key[1],
                value_kind=value_kind,
                observed_count=len(observed),
                values=sample_variable_values(observed, value_kind),
                canonical_kind=next((kind for kind in kinds if kind in _CANONICAL_KINDS), None),
            )
    return observations


#: The field and variable types whose values are compared in canonical spelling.
_CANONICAL_KINDS = frozenset({"number", "boolean"})


def without_sensitive_fields(
    contexts: PendingVariableContexts, field_definitions: Mapping[uuid.UUID, FieldDefinition]
) -> PendingVariableContexts:
    """``contexts`` less those of a field marked sensitive, for the value-drift detector.

    The planner's contexts as much as ``authored_token_observations``' own: a
    drift row stores the novel values themselves and an alert quotes them, and
    a field someone flagged as PII or a secret must not have its raw values
    copied out to either. A context whose field is not among
    ``field_definitions`` is kept, as before.
    """
    return {
        key: context
        for key, context in contexts.items()
        if (definition := field_definitions.get(key[2])) is None
        or definition.sensitivity == Sensitivity.none
    }


_NAME_CLEAN_PATTERN = re.compile(r"[^a-z0-9_]+")


def display_name_candidates(token: str) -> list[str]:
    """Every display name a scan could give *token*, in the order it tries them.

    The pure half of :func:`derive_display_name`: candidates grow from the
    trailing path segments (``variant`` → ``extra_variant`` →
    ``page_data_extra_variant``), normalized to the strict variable-name grammar
    (lower-cased, anything outside ``[a-z0-9_]`` collapsed to ``_``, a ``v_``
    prefix when the result does not start with a letter). A non-dotted token has
    exactly one candidate, itself, untouched — the scan never normalizes a plain
    column name. Split out so ``core.variable_retirement`` can answer "did the
    scan write this name?" without an index and without restating the rules.
    """
    if "." not in token:
        return [token]
    segments = token.split(".")
    candidates: list[str] = []
    for take in range(1, len(segments) + 1):
        candidate = _NAME_CLEAN_PATTERN.sub("_", "_".join(segments[-take:]).lower()).strip("_")
        if not candidate:
            continue
        if not candidate[0].isalpha():
            candidate = f"v_{candidate}"
        candidates.append(candidate)
    return candidates


def derive_display_name(token: str, index: VariableIndex) -> str:
    """Short human name for a scan-discovered dotted path.

    The first :func:`display_name_candidates` entry not already claimed by any
    token in the index wins. Falls back to the raw path (legacy style) when
    every candidate is taken. Non-dotted tokens pass through unchanged — their
    single candidate is the token itself, and it is returned without consulting
    the index, exactly as before the split.
    """
    if "." not in token:
        return token
    for candidate in display_name_candidates(token):
        if index.resolve(candidate) is None:
            return candidate
    return token


def _backfill_source_name(session: Session, variable: Variable, token: str) -> None:
    """Stamp *token* as the adopted variable's scan identity, unless another holds it.

    ``source_name`` is unique per project and branch. A variable renamed through
    the API keeps its old ``source_name``, so a hand-made variable adopted by that
    same token must not claim it: the flush would violate
    ``uq_variable_project_source_name`` and fail every run that plans the column.
    The adoption itself still stands for this run.
    """
    holder = session.scalar(
        select(Variable.id).where(
            Variable.project_id == variable.project_id,
            Variable.branch_id == variable.branch_id,
            Variable.source_name == token,
            Variable.id != variable.id,
        )
    )
    if holder is not None:
        return
    session.flush()
    try:
        with session.begin_nested():
            variable.source_name = token
            session.flush()
    except IntegrityError:
        # A concurrent writer took the token between the check and the flush.
        logger.info(
            "source_name already held; leaving the adopted variable unstamped",
            extra={"variable_id": str(variable.id), "token": token},
        )


def ensure_variable(
    session: Session,
    project_id: uuid.UUID,
    name: str,
    inferred_type: str,
    branch_id: uuid.UUID | None = None,
    index: VariableIndex | None = None,
    json_schema: Mapping[str, Any] | None = None,
) -> int:
    """Create a Variable if it doesn't exist. Returns 1 if created, 0 if already exists.

    ``json_schema`` is the schema a CREATED variable starts with (an object
    property's ``{"type": "object"}``); an adopted variable keeps its own.

    Adoption goes through the ``VariableIndex`` (name, source_name and
    user-editable bindings), so a manually-created ``variant`` bound to
    ``page_data.extra.variant`` is adopted instead of duplicated. The index is
    scoped to ``branch_id`` (the scan's main branch) so a same-named variable on
    another plan branch is not treated as an existing match. Callers that loop
    over many columns should build the index once and pass it in; created
    variables are registered on it so later lookups in the same run see them.
    """
    if index is None:
        index = build_variable_index(session, project_id=project_id, branch_id=branch_id)

    existing = index.resolve(name)
    if existing is not None:
        # Backfill source_name for manually-created variables adopted by their
        # display name or binding, so later scans keep matching them.
        if existing.source_name is None:
            _backfill_source_name(session, existing, name)
            index.add(existing)
        return 0

    var = Variable(
        id=uuid.uuid4(),
        project_id=project_id,
        # Dotted paths get a short display name; identity stays on
        # source_name/bindings so adoption and attribution are unaffected.
        name=derive_display_name(name, index),
        source_name=name,
        variable_type=inferred_type,
        json_schema=copy.deepcopy(dict(json_schema)) if json_schema is not None else None,
        description=SCAN_PROVENANCE_DESCRIPTION,
        bindings=[name],
    )
    if branch_id is not None:
        var.branch_id = branch_id
    # Race-safe insert: two concurrent scan workers can discover the same
    # variable in the same bucket and attempt to insert simultaneously.
    # Keep this operation isolated in a SAVEPOINT so an IntegrityError does not
    # poison the outer transaction. The caller's pending work is flushed first:
    # ``begin_nested`` would otherwise flush it inside the ``try`` and a
    # violation of the caller's would be swallowed as this insert's.
    session.flush()
    try:
        with session.begin_nested():
            session.add(var)
            session.flush()
    except IntegrityError:
        logger.info(
            "Variable already inserted concurrently; skipping duplicate",
            # "name" is a reserved LogRecord attribute (the logger name); using it
            # as an extra raises KeyError, so log the variable name as
            # "variable_name".
            extra={
                "project_id": str(project_id),
                "variable_name": name,
                "branch_id": str(branch_id),
            },
        )
        return 0
    index.add(var)
    return 1
