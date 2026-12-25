"""The warehouse fake stays the shape of the interface it stands in for."""

import inspect
from datetime import UTC, datetime

import pytest

from tripl.core.adapters.base import BaseAdapter
from tripl.tests._fake_warehouse import FakeWarehouse

_OVERRIDDEN = sorted(
    name
    for name, member in vars(FakeWarehouse).items()
    if inspect.isfunction(member) and hasattr(BaseAdapter, name) and not name.startswith("__")
)
_BUCKETED = {
    "get_time_bucketed_counts": "count_rows",
    "get_time_bucketed_breakdown_counts_multi": "breakdown_count_rows",
    "get_time_bucketed_aggregate": "aggregate_rows",
    "get_time_bucketed_aggregate_breakdown": "aggregate_breakdown_rows",
    "get_time_bucketed_multi_aggregate": "multi_aggregate_rows",
    "get_time_bucketed_multi_aggregate_breakdown": "multi_aggregate_breakdown_rows",
}


def _arguments(method: str) -> dict[str, object]:
    """A value for every parameter of ``method``, by its own name."""
    values: dict[str, object] = {
        "time_from": datetime(2026, 1, 1, 10, tzinfo=UTC),
        "time_to": datetime(2026, 1, 1, 12, tzinfo=UTC),
        "regular_columns": ["event_name"],
        "json_columns": ["payload"],
        "json_value_paths": {"payload": ["user.id"]},
        "specs": [],
    }
    names = [name for name in inspect.signature(getattr(BaseAdapter, method)).parameters]
    return {name: values.get(name) for name in names if name != "self"}


@pytest.mark.parametrize("method", _OVERRIDDEN)
def test_fake_takes_the_arguments_the_interface_declares(method: str) -> None:
    def shape(owner: type) -> list[tuple[str, object, object]]:
        parameters = inspect.signature(getattr(owner, method)).parameters.values()
        return [(p.name, p.kind, p.default) for p in parameters]

    assert shape(FakeWarehouse) == shape(BaseAdapter)


@pytest.mark.parametrize("method", sorted(n for n in vars(BaseAdapter) if "time_bucketed" in n))
def test_every_bucketed_read_is_cut_to_its_window_and_recorded(method: str) -> None:
    if method not in _BUCKETED:
        # Derived from a covered read, or renders SQL and reads nothing.
        assert method not in BaseAdapter.__abstractmethods__
        return
    rows = [(datetime(2026, 1, 1, hour), hour) for hour in (9, 10, 11, 12)]
    warehouse = FakeWarehouse(**{_BUCKETED[method]: rows})
    arguments = _arguments(method)

    answer = getattr(warehouse, method)(**arguments)

    assert answer[-1] == rows[1:3]
    assert warehouse.calls_to(method) == [arguments]


@pytest.mark.parametrize("method", sorted(_BUCKETED))
def test_a_read_the_test_did_not_seed_fails_it(method: str) -> None:
    with pytest.raises(AssertionError, match=_BUCKETED[method]):
        getattr(FakeWarehouse(), method)(**_arguments(method))
