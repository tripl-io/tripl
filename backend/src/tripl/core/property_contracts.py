"""Translate typed event properties into warehouse ``FieldContractExpectation`` checks.

Checks run per event type because a scan cannot filter warehouse rows per event.
An event-level rule therefore becomes a check only when it holds for the whole type.
``required_null_violation`` needs every event to require the property. A missing path counts
as NULL. The allowed rate is 1 minus the lowest presence threshold of those events.
``enum_violation`` accepts the union of the events' documented values for a scalar type. An event
that does not list the property adds the global list, and one empty list means no check.
Schema ``pattern`` gives ``regex_violation``; ``minimum`` and ``maximum`` give ``range_violation``.
Enum, regex and range checks tolerate no bad rows. Scans and event health must both read
through :func:`load_typed_properties` so they judge the same events and variables.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.core.adapters.base import FieldContractExpectation
from tripl.core.analyzers._event_generator_variables import VariableIndex
from tripl.core.id_chunks import chunked
from tripl.core.property_drift import effective_threshold
from tripl.json_paths import split_property_field
from tripl.models.event import Event, EventStatus
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride

#: How many properties of one event type get contracts in one check. Every
#: property adds up to four expectations to the shared contract statement, and
#: each one extracts the path per row; the cap keeps a type with a very wide
#: property list from multiplying the cost of the scan. Sorted by path, so the
#: same properties are checked on every run.
MAX_PROPERTY_CONTRACTS_PER_EVENT_TYPE = 50

# ``variable_type``s whose value is one scalar, and so can be an enum.
_SCALAR_TYPES = frozenset({"string", "number", "boolean", "date", "datetime"})


@dataclass(frozen=True)
class PropertyListing:
    """One event's entry for the property: its property-list row."""

    required: bool
    # The event's override of the allowed values; ``None``: the global list.
    values: Sequence[str] | None = None
    # The event's ``required_presence_threshold``; ``None``: the default.
    presence_threshold: float | None = None


@dataclass(frozen=True)
class TypedProperty:
    """A variable as a property of one event type's events."""

    # ``<json_column>.<path>``: where the value lives in the warehouse.
    source: str
    variable_type: str
    json_schema: Mapping[str, Any] | None = None
    allowed_values: Sequence[str] = ()
    listings: Sequence[PropertyListing] = field(default_factory=tuple)
    # How many (non-archived) events the type has, listing the property or not.
    type_event_count: int = 0


def property_source(variable: Variable, json_columns: Collection[str] | None) -> str | None:
    """Return the ``<json_column>.<path>`` source token for a variable, if any.

    Uses the first valid dotted path from ``VariableIndex.source_tokens_of``
    whose column is in ``json_columns`` (when given), matching property drift.
    """
    for token in VariableIndex.source_tokens_of(variable):
        try:
            prop = split_property_field(token)
        except ValueError:
            continue
        if prop is not None and (json_columns is None or prop[0] in json_columns):
            return token
    return None


# (variable_id, event_id, required, values) — one property-list row.
ListingRow = tuple[uuid.UUID, uuid.UUID, bool, Sequence[str] | None]


def typed_properties_by_type(
    *,
    events: Mapping[uuid.UUID, tuple[uuid.UUID, float | None]],
    listing_rows: Iterable[ListingRow],
    variables: Iterable[Variable],
    json_columns: Collection[str] | None = None,
) -> dict[uuid.UUID, list[TypedProperty]]:
    """Build each event type's typed properties from raw event, listing, and variable rows.

    ``events`` maps event id to ``(event_type_id, presence_threshold)`` for
    non-archived events; ``variables`` excludes scan-excluded rows. Only one
    variable (first by name) owns checks per path per event type.
    """
    event_counts: dict[uuid.UUID, int] = {}
    for event_type_id, _threshold in events.values():
        event_counts[event_type_id] = event_counts.get(event_type_id, 0) + 1
    # Map variable_id to {event_type_id: [PropertyListing, ...]}.
    listings: dict[uuid.UUID, dict[uuid.UUID, list[PropertyListing]]] = {}
    for variable_id, event_id, required, values in listing_rows:
        if event_id not in events:
            continue
        event_type_id, threshold = events[event_id]
        listings.setdefault(variable_id, {}).setdefault(event_type_id, []).append(
            PropertyListing(
                required=bool(required),
                values=None if values is None else [str(value) for value in values],
                presence_threshold=threshold,
            )
        )
    # By name, so when two variables share a path the same one wins every run.
    ordered = sorted(variables, key=lambda variable: (variable.name, str(variable.id)))
    out: dict[uuid.UUID, dict[str, TypedProperty]] = {}
    for variable in ordered:
        source = property_source(variable, json_columns)
        if source is None:
            continue
        for event_type_id, entries in listings.get(variable.id, {}).items():
            out.setdefault(event_type_id, {}).setdefault(
                source,
                TypedProperty(
                    source=source,
                    variable_type=str(variable.variable_type),
                    json_schema=variable.json_schema,
                    allowed_values=[str(value) for value in variable.allowed_values or []],
                    listings=tuple(entries),
                    type_event_count=event_counts.get(event_type_id, 0),
                ),
            )
    return {
        event_type_id: sorted(props.values(), key=lambda prop: prop.source)
        for event_type_id, props in out.items()
    }


def load_typed_properties(
    session: Session,
    *,
    event_type_ids: Sequence[uuid.UUID],
    json_columns: Collection[str] | None = None,
) -> dict[uuid.UUID, list[TypedProperty]]:
    """Each type's typed properties, of ``json_columns`` only when given."""
    events: dict[uuid.UUID, tuple[uuid.UUID, float | None]] = {}
    for chunk in chunked(event_type_ids):
        for event_id, event_type_id, threshold in session.execute(
            select(Event.id, Event.event_type_id, Event.required_presence_threshold).where(
                Event.event_type_id.in_(chunk),
                Event.status != EventStatus.archived.value,
            )
        ):
            events[event_id] = (event_type_id, threshold)
    listing_rows: list[ListingRow] = []
    for chunk in chunked(list(events)):
        listing_rows.extend(
            session.execute(
                select(
                    VariableEventValueOverride.variable_id,
                    VariableEventValueOverride.event_id,
                    VariableEventValueOverride.required,
                    VariableEventValueOverride.values,
                ).where(VariableEventValueOverride.event_id.in_(chunk))
            ).tuples()
        )
    variables: list[Variable] = []
    for chunk in chunked(list({row[0] for row in listing_rows})):
        variables.extend(
            session.scalars(
                select(Variable).where(
                    Variable.id.in_(chunk),
                    # Excluding a variable from scans is an instruction to stop judging it.
                    Variable.excluded_from_scans.is_(False),
                )
            )
        )
    return typed_properties_by_type(
        events=events, listing_rows=listing_rows, variables=variables, json_columns=json_columns
    )


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _enum_spellings(variable_type: str, value: str) -> list[str]:
    """The texts a documented value may come back as from the warehouse.

    Extraction yields a JSON number as text, and ``10`` may be documented as
    ``10.0`` (or the other way round), so a number is accepted in both its
    documented and its canonical spelling.
    """
    spellings = [value]
    if variable_type == "number":
        try:
            number = float(value)
        except ValueError:
            return spellings
        if math.isfinite(number):
            canonical = str(int(number)) if number.is_integer() else repr(number)
            if canonical not in spellings:
                spellings.append(canonical)
    return spellings


def _required_expectation(prop: TypedProperty) -> FieldContractExpectation | None:
    listings = prop.listings
    if not listings or len(listings) < prop.type_event_count:
        return None
    if not all(listing.required for listing in listings):
        return None
    presence = min(effective_threshold(listing.presence_threshold) for listing in listings)
    return FieldContractExpectation(
        field_name=prop.source,
        drift_type="required_null_violation",
        threshold=max(0.0, min(1.0, 1.0 - presence)),
    )


def _enum_expectation(prop: TypedProperty) -> FieldContractExpectation | None:
    if prop.variable_type not in _SCALAR_TYPES or not prop.listings:
        return None
    documented = [
        prop.allowed_values if listing.values is None else listing.values
        for listing in prop.listings
    ]
    if len(prop.listings) < prop.type_event_count:
        # An event that does not list the property has no override: the global
        # list is all that speaks for its rows.
        documented.append(prop.allowed_values)
    options: list[str] = []
    for values in documented:
        if not values:
            # One event leaves the property undocumented: nothing to hold the
            # type's rows to.
            return None
        for value in values:
            for spelling in _enum_spellings(prop.variable_type, str(value)):
                if spelling not in options:
                    options.append(spelling)
    return FieldContractExpectation(
        field_name=prop.source,
        drift_type="enum_violation",
        threshold=0.0,
        enum_options=tuple(options),
    )


def property_contract_expectations(
    properties: Sequence[TypedProperty],
) -> list[FieldContractExpectation]:
    """Every expectation the properties' types and lists imply, by path."""
    expectations: list[FieldContractExpectation] = []
    ordered = sorted(properties, key=lambda prop: prop.source)
    for prop in ordered[:MAX_PROPERTY_CONTRACTS_PER_EVENT_TYPE]:
        required = _required_expectation(prop)
        if required is not None:
            expectations.append(required)
        enum = _enum_expectation(prop)
        if enum is not None:
            expectations.append(enum)

        schema = prop.json_schema or {}
        pattern = schema.get("pattern")
        if isinstance(pattern, str) and pattern:
            expectations.append(
                FieldContractExpectation(
                    field_name=prop.source,
                    drift_type="regex_violation",
                    threshold=0.0,
                    regex=pattern,
                )
            )
        minimum = _finite_number(schema.get("minimum"))
        maximum = _finite_number(schema.get("maximum"))
        if minimum is not None or maximum is not None:
            expectations.append(
                FieldContractExpectation(
                    field_name=prop.source,
                    drift_type="range_violation",
                    threshold=0.0,
                    min_value=minimum,
                    max_value=maximum,
                )
            )
    return expectations
