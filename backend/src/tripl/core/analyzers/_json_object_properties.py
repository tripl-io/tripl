"""Identify user-documented JSON paths that must not be folded into object properties.

``json_paths.object_property_paths`` folds scan-only nested leaves into one
object property. Paths claimed by ``variable_retirement.human_claim`` or listed
on an event's property list stay dotted (or keep their chosen object boundary)
so the fold never drops a user-documented variable. Excluded variables are not
protected because exclusion asks the scan to stop tracking them.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.core.analyzers._event_generator_variables import VariableIndex
from tripl.core.variable_retirement import KeptReason, human_claim
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride


def documented_json_paths(
    session: Session,
    *,
    project_id: uuid.UUID,
    index: VariableIndex,
) -> set[str]:
    """Every dotted warehouse token of a variable a person documented.

    Dotted is all the planner needs: it only reads tokens under one of its
    JSON columns, and a scalar column's name never has a path below it.
    """
    variables = [
        variable
        for variable in index.variables()
        if not variable.excluded_from_scans
        and any("." in token for token in VariableIndex.source_tokens_of(variable))
    ]
    if not variables:
        return set()
    listed = set(
        session.execute(
            select(VariableEventValueOverride.variable_id)
            .where(
                VariableEventValueOverride.project_id == project_id,
                VariableEventValueOverride.variable_id.in_([v.id for v in variables]),
            )
            .distinct()
        ).scalars()
    )
    documented: set[str] = set()
    for variable in variables:
        claim = human_claim(variable)
        if variable.id not in listed and claim in (None, KeptReason.EXCLUDED):
            continue
        documented.update(
            token for token in VariableIndex.source_tokens_of(variable) if "." in token
        )
    return documented


def is_object_property(variable: Variable) -> bool:
    """Return whether ``variable`` is a ``json`` variable with an ``object`` schema.

    Used by samplers to request whole objects and by replay to skip grouping on it.
    """
    schema = variable.json_schema or {}
    return variable.variable_type == "json" and schema.get("type") == "object"
