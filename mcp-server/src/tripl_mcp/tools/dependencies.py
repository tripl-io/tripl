"""Dependency lookup tool: what depends on a plan entity (read-only)."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from tripl_cli.api import dependencies, send

from tripl_mcp.enums import DependencyEntityKind
from tripl_mcp.runtime import client_for
from tripl_mcp.tools._common import DEPENDENCY_EDGE_LIMIT, READ_ONLY

_DIRECTIONS = ("upstream", "downstream")


def _cap_edges(data: Any) -> Any:
    """Keep the first ``DEPENDENCY_EDGE_LIMIT`` edges per direction and say what was dropped.

    The route does not limit its lists. ``counts_by_kind`` and
    ``possible_counts_by_kind`` stay whole for the first hop downstream, and
    ``*_dropped`` says how many edges were cut.
    """
    if not isinstance(data, dict):
        return data
    capped = dict(data)
    dropped: dict[str, int] = {}
    for direction in _DIRECTIONS:
        edges = data.get(direction)
        if isinstance(edges, list) and len(edges) > DEPENDENCY_EDGE_LIMIT:
            capped[direction] = edges[:DEPENDENCY_EDGE_LIMIT]
            dropped[direction] = len(edges) - DEPENDENCY_EDGE_LIMIT
    if dropped:
        for direction, count in dropped.items():
            capped[f"{direction}_dropped"] = count
        capped["note"] = (
            f"Only the first {DEPENDENCY_EDGE_LIMIT} edges per direction are shown "
            "(nearest hop first, then metric, alert_rule, event and the other kinds). "
            "counts_by_kind and possible_counts_by_kind count every first-hop "
            "downstream edge; the *_dropped fields say how many edges were cut."
        )
    return capped


async def get_dependencies(
    slug: str,
    kind: DependencyEntityKind,
    entity_id: str,
    ctx: Context,
    depth: int | None = None,
    branch_id: str | None = None,
) -> Any:
    client = client_for(ctx)
    data = await send(
        client,
        dependencies.get_dependencies(slug, kind, entity_id, depth=depth, branch=branch_id),
    )
    return _cap_edges(data)


def register(mcp: MCPServer) -> None:
    mcp.tool(
        name="get_dependencies",
        annotations=READ_ONLY,
        description=(
            "List what depends on one plan entity (downstream: metrics, alert rules, "
            "fact tables, relations, other plan objects that would be affected by "
            "changing or removing it) and what it is built on (upstream). Call it "
            "before renaming, deprecating or removing an event or a property. kind "
            "is event, event_type, field, variable, metric, fact_table, alert_rule "
            "or relation; a property is a 'variable' (its id comes from "
            "list_variables or get_event_properties) and a field's id comes from "
            "get_event_type_fields. depth is 1 (direct, the default) or 2 (also "
            "what those depend on). Reads the live main plan unless branch_id is "
            "given. Each edge has kind, id, name, relation, certainty (direct, or "
            "possible for a name match), url_hint and depth. An id that resolves "
            "to nothing is not an error: entity.exists is false. At most "
            f"{DEPENDENCY_EDGE_LIMIT} edges per direction are returned, with "
            "upstream_dropped or downstream_dropped saying how many were cut; "
            "edges come nearest hop first. counts_by_kind (direct) and "
            "possible_counts_by_kind count every first-hop downstream edge, cut or "
            "not; upstream has no count. Requires a tk_r_ or tk_w_ key."
        ),
    )(get_dependencies)
