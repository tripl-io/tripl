"""Every API operation is served at one address."""

from __future__ import annotations

from collections import defaultdict

from tripl.api.v1 import variables
from tripl.tests.test_rbac import iter_api_routes


def test_no_handler_is_registered_under_two_paths() -> None:
    paths: defaultdict[object, set[str]] = defaultdict(set)
    for path, route in iter_api_routes():
        paths[route.endpoint].add(path)
    assert paths
    assert [sorted(found) for found in paths.values() if len(found) > 1] == []


def test_property_handlers_are_served_only_under_properties() -> None:
    served = [
        path for path, route in iter_api_routes() if route.endpoint.__module__ == variables.__name__
    ]
    assert len(served) == len(variables.router.routes)
    base = "/api/v1/projects/{slug}/properties"
    assert [path for path in served if path != base and not path.startswith(f"{base}/")] == []
