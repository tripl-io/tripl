"""Tool registration for the tripl MCP server."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from tripl_mcp.tools import (
    branches,
    dependencies,
    docs,
    events,
    monitoring,
    plan,
    scans,
    search,
    validation,
)


def register_all(mcp: MCPServer) -> None:
    search.register(mcp)
    events.register(mcp)
    plan.register(mcp)
    branches.register(mcp)
    scans.register(mcp)
    monitoring.register(mcp)
    docs.register(mcp)
    validation.register(mcp)
    dependencies.register(mcp)
