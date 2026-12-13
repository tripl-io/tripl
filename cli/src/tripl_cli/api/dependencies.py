"""What depends on one plan entity, and what it is built on (``GET /dependencies``).

A read: any project member, viewers included, may call it. ``?branch=`` follows
the rule every plan read follows (see ``api/branches.py``): omitted means the
live main plan. An id that no longer resolves is not a 404; the answer's
``entity.exists`` is false.
"""

from __future__ import annotations

from tripl_cli.api.request import ApiRequest

DEPENDENCIES = "/projects/{slug}/dependencies"

ENDPOINTS: tuple[tuple[str, str], ...] = (("get", DEPENDENCIES),)

# ``DependencyEntityKind``, verbatim: what the ``entity`` parameter's
# ``<kind>:<uuid>`` can name. A property is a ``variable``.
ENTITY_KINDS = (
    "event",
    "event_type",
    "field",
    "variable",
    "metric",
    "fact_table",
    "alert_rule",
    "relation",
)

# ``depth`` is 1 (direct neighbours, the route's default) or 2 (neighbours of
# neighbours); the route answers 422 for anything else.
DEPTH_MAX = 2


def get_dependencies(
    slug: str,
    kind: str,
    entity_id: str,
    *,
    depth: int | None = None,
    branch: str | None = None,
) -> ApiRequest:
    """Answers ``{entity, upstream, downstream, counts_by_kind, possible_counts_by_kind}``.

    ``kind`` and ``entity_id`` travel as one query value, which httpx encodes,
    so neither can reach the path. ``None`` members are left off the wire.
    """
    return ApiRequest(
        "GET",
        DEPENDENCIES.format(slug=slug),
        params={"entity": f"{kind}:{entity_id}", "depth": depth, "branch": branch},
    )
