"""The input of the plan export's pure builders (``plan_export_service``).

``ExportPlan`` is everything ``build_json_schemas`` and ``build_codegen_model``
read, built once per request: from the live rows of one branch
(``plan_export_service.load_export_plan``) or from a merged plan's snapshot
(``_plan_export_merged.load_merged_export_plan``).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from tripl.core.event_properties import EventProperty, event_properties
from tripl.core.plan_validation import (
    STATUS_ARCHIVED,
    EventContext,
    PlanEvent,
    PlanEventType,
    PlanField,
    PlanSnapshot,
)


@dataclass(frozen=True)
class FieldMeta:
    display_name: str = ""
    description: str = ""
    order: int = 0


@dataclass(frozen=True)
class TypeMeta:
    display_name: str = ""
    description: str = ""
    # Field name -> presentation metadata.
    fields: Mapping[str, FieldMeta] = field(default_factory=dict)


@dataclass(frozen=True)
class VariableInfo:
    id: uuid.UUID
    name: str
    allowed_values: tuple[str, ...]
    variable_type: str = "string"
    json_schema: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ExportPlan:
    """Everything the builders read; built once per request."""

    snapshot: PlanSnapshot
    contexts: Mapping[uuid.UUID, EventContext]
    type_meta: Mapping[uuid.UUID, TypeMeta] = field(default_factory=dict)
    event_descriptions: Mapping[uuid.UUID, str] = field(default_factory=dict)
    variables: Sequence[VariableInfo] = ()

    def exported_events(self, event_type: PlanEventType) -> list[PlanEvent]:
        return [
            ev
            for ev in self.snapshot.events
            if ev.event_type_id == event_type.id and ev.status != STATUS_ARCHIVED
        ]

    def ordered_fields(self, event_type: PlanEventType) -> list[PlanField]:
        meta = self.type_meta.get(event_type.id, TypeMeta()).fields
        return sorted(
            event_type.fields.values(),
            key=lambda fd: (meta.get(fd.name, FieldMeta()).order, fd.name),
        )

    def field_values(self, event: PlanEvent, event_type: PlanEventType) -> dict[str, str]:
        """The event's non-empty stored values of its own type's fields."""
        ctx = self.contexts.get(event.id)
        if ctx is None:
            return {}
        return {
            fd.name: ctx.field_values[fd.name]
            for fd in self.ordered_fields(event_type)
            if ctx.field_values.get(fd.name)
        }

    def allowed_for(self, event: PlanEvent, token: str) -> tuple[str, ...]:
        ctx = self.contexts.get(event.id)
        if ctx is not None and token in ctx.overrides:
            return ctx.overrides[token]
        return self.snapshot.variable_allowed.get(token, ())

    def overrides_for(self, event: PlanEvent) -> dict[str, list[str]]:
        """The event's per-event variable overrides, token -> values, tokens sorted."""
        ctx = self.contexts.get(event.id)
        if ctx is None:
            return {}
        return {token: list(ctx.overrides[token]) for token in sorted(ctx.overrides)}

    def properties(self, event: PlanEvent, event_type: PlanEventType) -> list[EventProperty]:
        """The event's typed JSON properties (F23), by field then path."""
        ctx = self.contexts.get(event.id)
        if ctx is None:
            return []
        return event_properties(
            ctx.field_values,
            [fd.name for fd in event_type.fields.values() if fd.field_type == "json"],
            token_types=self.snapshot.variable_types,
            required_tokens=ctx.required_tokens,
            allowed_for=lambda token: self.allowed_for(event, token),
        )

    def token_names(self) -> dict[str, str]:
        """Every token -> the display name of the variable that won it."""
        names: dict[str, str] = {}
        for var in self.variables:
            for token in self.snapshot.variable_tokens.get(var.id, ()):
                names[token] = var.name
        return names
