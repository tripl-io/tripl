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
# marker the model has: ``Variable`` has no ``created_by`` or ``origin`` column.
# ``core.variable_retirement`` imports this exact string to match it. A user who
# edits the description has taken ownership of the row, so it is not retired.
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
    # True only when ``values`` were observed for this event alone
    # (``authored_token_observations``); False for column- or config-wide samples.
    per_event: bool = False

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
        """Return this context with ``other``'s observations added.

        The union is counted before it is trimmed; past ``cardinality_threshold``
        it turns ``high``. With ``rescan``, ``other`` is one run's window onto this
        stored context. Its ``high`` kind alone does not demote a stored ``low``
        list, because a sampled JSON path always reads ``high``. An empty window
        keeps the stored list and kind. A newly measured presence rate wins.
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
    """Token-to-Variable lookup across ``name``, ``source_name``, and ``bindings``.

    Built once per run so scans adopt user variables by binding instead of
    creating duplicates. When two variables claim one token, the first by ``name``
    wins deterministically.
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
        """Return warehouse source tokens for ``variable``, most authoritative first.

        Inverts :meth:`tokens_of`: leads with ``source_name``, then ``bindings``,
        then ``name``, because display names are shortened (for example,
        ``property.Aalter`` becomes ``aalter``) and no longer name the warehouse path.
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
        """Return every excluded variable id in the index, including shadowed ones.

        Scans never record contexts for an excluded variable, so a row deleted by
        ``sync_variable_contexts`` would be lost for good. Do not derive this set from
        ``_by_token``: it omits a variable whose tokens are all claimed by another.
        """
        return set(self._excluded_ids)

    def __len__(self) -> int:
        # Replay callers test the index for truth to mean "there are variables to
        # match". Without ``__len__`` an empty index would be truthy.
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
    """Bring stored ``VariableValue`` contexts in line with this run.

    Re-observed rows are folded in place, and ``contexts`` then holds the folded
    facts for the drift detectors. An unobserved row is deleted only when its field
    is in ``rewritten_fields``. Rows of excluded variables are always kept: this run
    cannot record them again, and excluding a variable can itself rewrite the field
    because its token is no longer normalized. Returns how many rows hold a
    non-empty values list that is new or changed.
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

    ``presence`` maps raw JSON-path tokens to their measured presence rate from
    ``fold_json_properties``; unmeasured paths are omitted.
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
    """Collect raw values for fields authored as a single ``${variable}`` token.

    Feeds value-drift detection only (not persisted as ``VariableValue`` rows)
    for low-cardinality columns left as literals. Skips sensitive fields and
    sets ``canonical_kind`` for ``number``/``boolean`` comparison.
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
                per_event=True,
            )
    return observations


#: The field and variable types whose values are compared in canonical spelling.
_CANONICAL_KINDS = frozenset({"number", "boolean"})


def without_sensitive_fields(
    contexts: PendingVariableContexts, field_definitions: Mapping[uuid.UUID, FieldDefinition]
) -> PendingVariableContexts:
    """Filter out contexts on sensitive fields before value-drift detection.

    Drift rows and alerts quote raw novel values, so PII and secret fields must
    be excluded. Contexts whose field id is absent from ``field_definitions`` stay.
    """
    return {
        key: context
        for key, context in contexts.items()
        if (definition := field_definitions.get(key[2])) is None
        or definition.sensitivity == Sensitivity.none
    }


_NAME_CLEAN_PATTERN = re.compile(r"[^a-z0-9_]+")


def display_name_candidates(token: str) -> list[str]:
    """Return candidate display names for ``token``, from shortest suffix to full path.

    Dotted paths normalize to lowercase ``[a-z0-9_]`` (prefixed with ``v_`` if
    non-alpha); non-dotted tokens return ``[token]`` unchanged. Shared with
    ``core.variable_retirement`` to detect user renames.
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
    """Derive a short unused display name for a dotted path, or pass plain names through.

    Picks the first unclaimed entry in :func:`display_name_candidates`, falling
    back to the raw dotted path if all candidates are taken.
    """
    if "." not in token:
        return token
    for candidate in display_name_candidates(token):
        if index.resolve(candidate) is None:
            return candidate
    return token


def _backfill_source_name(session: Session, variable: Variable, token: str) -> None:
    """Stamp ``source_name = token`` on an adopted variable if unclaimed on this branch.

    Checks for an existing holder and isolates the flush in a SAVEPOINT so
    ``uq_variable_project_source_name`` collisions leave the outer transaction intact.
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
    """Create a ``Variable`` if missing on ``branch_id``; return 1 if created, else 0.

    Resolves via ``index`` (name, ``source_name``, bindings) so user variables are
    adopted rather than duplicated. Applies ``json_schema`` only on creation and
    registers new variables on ``index``. When a concurrent writer inserts the
    variable first, returns 0 and leaves ``index`` without it.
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
    # Flush caller work first so ``begin_nested`` does not flush unrelated rows
    # inside the ``try`` and swallow their IntegrityError as a duplicate variable.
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
