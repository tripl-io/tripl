"""Project templates as immutable, deterministic data.

A template defines starter event types, fields, variables, and draft events with
no database IDs, timestamps, or randomness so seeding is reproducible.
Metric and alert-rule suggestions are informational only because both require
workspace-specific configuration and are never created by the seeder.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from tripl.models.domain_enums import FieldDefinitionType
from tripl.models.variable import VariableType

# Mirrors ``MetricKind`` and the event_composition ``composition`` values of
# ``MetricDefinition`` so a suggestion maps onto POST metric-definitions.
MetricSuggestionKind = Literal["event_composition", "fact", "sql"]
MetricSuggestionComposition = Literal["single", "ratio"]
MetricSuggestionNeeds = Literal["scan", "data_source"]
AlertSuggestionNeeds = Literal["alert_destination"]


@dataclass(frozen=True, slots=True)
class TemplateField:
    name: str
    display_name: str
    field_type: FieldDefinitionType
    is_required: bool = False
    enum_options: tuple[str, ...] | None = None
    description: str = ""


@dataclass(frozen=True, slots=True)
class TemplateEventType:
    name: str
    display_name: str
    description: str
    color: str
    fields: tuple[TemplateField, ...]


@dataclass(frozen=True, slots=True)
class TemplateVariable:
    name: str
    variable_type: VariableType
    description: str
    allowed_values: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TemplateEvent:
    event_type: str
    name: str
    title: str
    description: str
    tags: tuple[str, ...] = ()
    # (field_name, value). A value is a literal or a ``${variable}`` reference.
    field_values: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class TemplateMetricSuggestion:
    name: str
    display_name: str
    description: str
    kind: MetricSuggestionKind
    # Only for ``event_composition``: ``single`` counts ``numerator_event``,
    # ``ratio`` divides it by ``denominator_event``. ``fact`` and ``sql``
    # suggestions read a data source and reference no plan event.
    composition: MetricSuggestionComposition | None = None
    numerator_event: str | None = None
    denominator_event: str | None = None
    needs: MetricSuggestionNeeds = "scan"


@dataclass(frozen=True, slots=True)
class TemplateAlertSuggestion:
    name: str
    description: str
    needs: AlertSuggestionNeeds = "alert_destination"


@dataclass(frozen=True, slots=True)
class TemplateCounts:
    event_types: int
    fields: int
    events: int
    variables: int
    metric_suggestions: int
    alert_suggestions: int


@dataclass(frozen=True, slots=True)
class ProjectTemplate:
    id: str
    version: int
    name: str
    description: str
    branch_name: str
    event_types: tuple[TemplateEventType, ...]
    variables: tuple[TemplateVariable, ...]
    events: tuple[TemplateEvent, ...]
    metric_suggestions: tuple[TemplateMetricSuggestion, ...] = field(default=())
    alert_suggestions: tuple[TemplateAlertSuggestion, ...] = field(default=())

    def counts(self) -> TemplateCounts:
        return TemplateCounts(
            event_types=len(self.event_types),
            fields=sum(len(et.fields) for et in self.event_types),
            events=len(self.events),
            variables=len(self.variables),
            metric_suggestions=len(self.metric_suggestions),
            alert_suggestions=len(self.alert_suggestions),
        )
