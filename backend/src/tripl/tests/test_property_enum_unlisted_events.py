"""The enum contract when some events of the type do not list the property."""

from __future__ import annotations

import pytest

from tripl.core.property_contracts import (
    PropertyListing,
    TypedProperty,
    property_contract_expectations,
)


@pytest.mark.parametrize(
    ("global_values", "overrides", "type_events", "options"),
    [
        (("home", "cart"), (("home",),), 2, ("home", "cart")),
        (("cart",), (("home",),), 3, ("home", "cart")),
        ((), (("home",),), 2, None),
        (("home", "cart"), (("home",),), 1, ("home",)),
        ((), (("home",), ("cart",)), 2, ("home", "cart")),
    ],
)
def test_unlisted_events_are_held_to_the_global_list(
    global_values: tuple[str, ...],
    overrides: tuple[tuple[str, ...], ...],
    type_events: int,
    options: tuple[str, ...] | None,
) -> None:
    prop = TypedProperty(
        source="props.screen",
        variable_type="string",
        allowed_values=global_values,
        listings=tuple(PropertyListing(required=False, values=values) for values in overrides),
        type_event_count=type_events,
    )
    enums = [
        e.enum_options
        for e in property_contract_expectations([prop])
        if e.drift_type == "enum_violation"
    ]
    assert enums == ([] if options is None else [options])
