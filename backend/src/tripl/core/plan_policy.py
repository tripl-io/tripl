"""Data contract for extension plan policies (``Extension.plan_policy_violations``).

Core invokes extension policies at three :data:`PolicyPhase` points:
- ``validate``: ``POST /projects/{slug}/plan/validate`` (violations missing ``item_ref`` drop).
- ``merge``: branch merge after core gates, given merge-base and branch snapshots
  (``plan_revision_service.build_plan_snapshot``); blocking violations return 409.
- ``direct_edit``: writes to main (no ``?branch=``); blocking violations return 409.

Plain data only so core never imports extension types.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

PolicyPhase = Literal["validate", "merge", "direct_edit"]
PolicySeverity = Literal["error", "warning"]


@dataclass(frozen=True)
class PolicyViolation:
    """One broken policy rule. ``error`` blocks a merge or main write; ``warning`` never does.

    ``rule`` is a stable machine key and ``message`` is user-facing text. ``approver_ids`` lists
    users whose branch approval would clear the violation. The core only passes it on: the policy
    must check ``PlanPolicyContext.approver_ids`` itself and stop returning the violation.
    """

    rule: str
    message: str
    severity: PolicySeverity = "error"
    item_ref: str | None = None
    entity_type: str | None = None
    entity: str | None = None
    field: str | None = None
    approver_ids: tuple[uuid.UUID, ...] = ()

    @property
    def blocking(self) -> bool:
        return self.severity == "error"

    def as_json(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "message": self.message,
            "severity": self.severity,
            "entity_type": self.entity_type,
            "entity": self.entity,
            "field": self.field,
            "approver_ids": [str(user_id) for user_id in self.approver_ids],
        }


@dataclass(frozen=True)
class PolicyCall:
    """One call in a ``validate`` batch after plan resolution.

    ``event_type`` is the resolved plan name or the raw input. ``name`` may hold
    ``${...}`` runtime holes. ``field_names`` combines fields and properties;
    ``complete`` is true for a whole captured payload where absence is real.
    """

    ref: str
    event_type: str | None
    name: str | None
    identity: str | None
    event_id: uuid.UUID | None
    field_names: tuple[str, ...]
    complete: bool


@dataclass(frozen=True)
class PlanPolicyContext:
    """Policy evaluation context; fields unused by a phase stay empty.

    ``branch_id`` is ``None`` on main. For ``merge``, ``approver_ids`` contains
    only approvals of the branch's current content, not earlier revisions.
    """

    phase: PolicyPhase
    organization_id: uuid.UUID
    project_id: uuid.UUID
    project_slug: str
    branch_id: uuid.UUID | None = None
    actor_id: uuid.UUID | None = None
    calls: Sequence[PolicyCall] = ()
    base_snapshot: Mapping[str, Any] | None = None
    branch_snapshot: Mapping[str, Any] | None = None
    author_id: uuid.UUID | None = None
    approver_ids: frozenset[uuid.UUID] = field(default_factory=frozenset)


def blocking(violations: Sequence[PolicyViolation]) -> list[PolicyViolation]:
    return [violation for violation in violations if violation.blocking]


def refusal_detail(violations: Sequence[PolicyViolation]) -> dict[str, Any]:
    """The 409 body a refused merge or main write answers with."""
    count = len(violations)
    noun = "rule" if count == 1 else "rules"
    return {
        "message": f"Blocked by {count} plan {noun}: "
        + " ".join(violation.message for violation in violations),
        "policy_violations": [violation.as_json() for violation in violations],
    }
