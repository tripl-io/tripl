"""Identify unreferenced scan-created variables that are safe to retire.

A variable is retirable only when created by a scan, untouched by a user, and
unreferenced by both observed contexts and stored ``${token}`` values. Both checks
are required because neither implies the other (for example, an event merge can
remove contexts while a stored field value still references the token).

Pure module shared by async API endpoints and the sync scan worker so both apply
one retirement policy.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field

from tripl.core.analyzers._event_generator_variables import (
    SCAN_PROVENANCE_DESCRIPTION,
    VariableIndex,
    display_name_candidates,
)
from tripl.core.name_template import variable_tokens
from tripl.core.property_schema import is_scan_inferred_schema
from tripl.models.variable import Variable

__all__ = [
    "SCAN_PROVENANCE_DESCRIPTION",
    "KeptReason",
    "RetirementPlan",
    "human_claim",
    "is_json_derived",
    "plan_retirement",
    "referenced_tokens",
    "tokens_of",
]

# ``_event_generator_variables.ensure_variable`` writes ``SCAN_PROVENANCE_DESCRIPTION``.
# It is the only scan-creation marker: ``Variable`` has no ``created_by`` or ``origin`` column.
# No scan may change ``description`` after insert, because a different text means a user
# took ownership of the row. Do not use ``source_name`` as the marker: adoption
# backfills it onto user-created rows.


class KeptReason:
    """Why a variable was not retired, as counted back to the operator.

    Strings rather than an enum because they are dictionary keys on the wire and
    in the audit payload; the API schema pins the exact set.
    """

    REFERENCED = "referenced"
    OBSERVED = "observed"
    DOCUMENTED = "documented"
    USER_EDITED = "user_edited"
    EXCLUDED = "excluded"


@dataclass(frozen=True)
class RetirementPlan:
    """Computed retirement plan without mutating rows.

    ``kept`` maps :class:`KeptReason` to counts; each variable is counted once
    under its first matching reason, ordered human-evidence first.
    """

    retirable: list[uuid.UUID] = field(default_factory=list)
    kept: dict[str, int] = field(default_factory=dict)
    scanned: int = 0

    def keep(self, reason: str) -> None:
        self.kept[reason] = self.kept.get(reason, 0) + 1


def tokens_of(variable: Variable) -> set[str]:
    """Return every ``${token}`` name that resolves to ``variable``.

    Delegates to ``VariableIndex.tokens_of`` (display name, ``source_name``,
    and bindings) so retirement never deletes a variable the scan still resolves.
    """
    return set(VariableIndex.tokens_of(variable))


def referenced_tokens(values: Iterable[str]) -> set[str]:
    """Extract the set of ``${token}`` names present anywhere in ``values``.

    Single pass over stored field values so per-variable checks are O(1) instead
    of running a ``LIKE`` query per variable.
    """
    found: set[str] = set()
    for value in values:
        found.update(variable_tokens(value))
    return found


def _human_claim(variable: Variable) -> str | None:
    """Return the :class:`KeptReason` that marks a user's row, or ``None`` if the scan owns it.

    Each check looks for a value no scan writes. Scans may refine ``json_schema`` after insert,
    so it is tested by shape. A renamed row is kept because the next scan could mint a deleted
    one again under the derived name, which loses the rename. A rename to another entry of
    ``display_name_candidates`` is not detected.
    """
    if variable.excluded_from_scans:
        # A tombstone is a deliberate instruction to the scan, and the row is
        # what carries it: deleting an excluded variable un-excludes the name
        # and the next scan mints it again.
        return KeptReason.EXCLUDED
    if variable.allowed_values:
        return KeptReason.DOCUMENTED
    if variable.description != SCAN_PROVENANCE_DESCRIPTION:
        return KeptReason.USER_EDITED
    # Any schema outside scan-inferable fragments was written by a user.
    if not is_scan_inferred_schema(variable.json_schema):
        return KeptReason.USER_EDITED
    # Scans write ``bindings=[source_name]`` once; any other list is user-edited.
    expected_bindings = [variable.source_name] if variable.source_name else []
    if list(variable.bindings or []) != expected_bindings:
        return KeptReason.USER_EDITED
    # Rows without ``source_name`` have no scan-written name to compare against.
    if (
        variable.source_name
        and variable.name != variable.source_name
        and variable.name not in display_name_candidates(variable.source_name)
    ):
        return KeptReason.USER_EDITED
    return None


def human_claim(variable: Variable) -> str | None:
    """Public face of ``_human_claim``, for readers outside the sweep.

    The scan's object-property fold (``_json_object_properties``) asks the same
    question — "did a person make this variable theirs?" — and must get the same
    answer the sweep does, or it would fold away a property the sweep keeps.
    """
    return _human_claim(variable)


def is_json_derived(variable: Variable, json_columns: Collection[str]) -> bool:
    """Return whether ``variable`` was minted from a path inside a column in ``json_columns``.

    Every proper dotted prefix is checked because a JSON column's own name may contain dots.
    A dot alone proves nothing: a scalar ``Nested`` column is named like ``nested.col``.
    The sweep can defer all other variables, because a narrow window can replace a scalar
    column's stored ``${token}`` with a literal and make a live variable look unused.
    """
    source = variable.source_name
    if not source or "." not in source:
        return False
    segments = source.split(".")
    return any(".".join(segments[:take]) in json_columns for take in range(1, len(segments)))


def plan_retirement(
    variables: Sequence[Variable],
    *,
    referenced: set[str],
    with_contexts: set[uuid.UUID],
    with_drifts: set[uuid.UUID],
    with_overrides: set[uuid.UUID],
) -> RetirementPlan:
    """Partition ``variables`` into ``retirable`` ids and ``kept`` counts.

    ``referenced`` comes from :func:`referenced_tokens`. The three id sets come
    from indexed presence queries for observed contexts, drift triage
    (``with_drifts``), and per-event overrides (``with_overrides``). Pure.
    """
    plan = RetirementPlan(scanned=len(variables))
    for variable in variables:
        claimed = _human_claim(variable)
        if claimed is not None:
            plan.keep(claimed)
            continue
        if variable.id in with_drifts or variable.id in with_overrides:
            plan.keep(KeptReason.DOCUMENTED)
            continue
        if variable.id in with_contexts:
            plan.keep(KeptReason.OBSERVED)
            continue
        if tokens_of(variable) & referenced:
            # Stored value still names this token even with no observed context.
            plan.keep(KeptReason.REFERENCED)
            continue
        plan.retirable.append(variable.id)
    return plan
