"""What a route's dependency tree calls, for the route-gate audits."""

from typing import Any

from fastapi.routing import APIRoute


def gate_calls(route: APIRoute) -> set[Any]:
    """Every dependency in a route's tree, not only the ones declared on it.

    ``route.dependant.dependencies`` is direct children only, so a gate reached
    through a wrapper dependency (``docs.WriteCaller``) would be invisible.
    """
    calls: set[Any] = set()

    def walk(dependant: Any) -> None:
        for sub in dependant.dependencies:
            calls.add(sub.call)
            walk(sub)

    walk(route.dependant)
    return calls
