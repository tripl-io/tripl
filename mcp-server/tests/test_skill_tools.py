"""The agent skills name only tools and arguments the server registers.

``skills/instrument-tracking-plan`` tells a coding agent which MCP tools to call
and with which arguments: ``get_branch_diff(slug, branch_id)``,
``list_docs(slug, audience="agent")``. An agent calls what the page says, so a
renamed tool or argument there is a failed call on the user's machine. Each
call written in the skills, and each row of the reference's tool tables, is
read back against ``build_server()``.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest

from tripl_mcp.server import build_server

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = REPO_ROOT / "skills"
REFERENCE = SKILLS_ROOT / "instrument-tracking-plan" / "references" / "commands.md"

# `get_event(slug, event_id, branch_id)` inside a code span.
_CALL = re.compile(r"`(?P<tool>[a-z]+(?:_[a-z]+)+)\((?P<arguments>[^)`]*)\)`")
# `| `tool` | `arguments`… |` in the reference's MCP section.
_ROW = re.compile(r"^\|\s*`(?P<tool>[a-z_]+)`\s*\|(?P<arguments>[^|]*)\|", re.MULTILINE)


@pytest.fixture(scope="module")
def tools() -> dict[str, Any]:
    return {tool.name: tool for tool in asyncio.run(build_server().list_tools())}


def _argument_names(cell: str) -> set[str]:
    """``slug, event_id, branch_id?`` or ``slug, audience="agent"``: the names alone."""
    cell = cell.split("`:")[0].strip().strip("`")
    names = {re.split(r"[=?]", part.strip())[0].strip() for part in cell.split(",")}
    return {name for name in names if re.fullmatch(r"[a-z_]+", name)}


def _properties(tool: Any) -> set[str]:
    return set(dict(tool.input_schema).get("properties", {}))


def test_every_tool_call_in_the_skills_names_a_tool_and_its_arguments(
    tools: dict[str, Any],
) -> None:
    calls = [
        (page.name, match.group("tool"), match.group("arguments"))
        for page in sorted(SKILLS_ROOT.rglob("*.md"))
        for match in _CALL.finditer(page.read_text(encoding="utf-8"))
    ]
    assert calls, "found no tool calls in the skills - the regex is broken"
    wrong = [
        f"{page}: {tool}({arguments})"
        for page, tool, arguments in calls
        if tool not in tools or not _argument_names(arguments) <= _properties(tools[tool])
    ]
    assert not wrong, f"the skills call tools or arguments the server lacks: {wrong}"


def test_the_reference_tool_tables_name_registered_tools(tools: dict[str, Any]) -> None:
    text = REFERENCE.read_text(encoding="utf-8")
    section = text[text.index("\n## MCP tools\n") :]
    rows = list(_ROW.finditer(section))
    assert rows, "found no tool rows in the reference - the regex is broken"
    wrong = [
        f"{row.group('tool')}: {row.group('arguments').strip()}"
        for row in rows
        if row.group("tool") not in tools
        or not _argument_names(row.group("arguments")) <= _properties(tools[row.group("tool")])
    ]
    assert not wrong, f"{REFERENCE.name}'s tool tables name what the server lacks: {wrong}"


def test_the_mcp_path_keeps_the_diff_entries_that_change_event_calls() -> None:
    """A new value, renamed field or required field is not an ``event`` entry."""
    text = (REPO_ROOT / "skills" / "instrument-tracking-plan" / "SKILL.md").read_text()
    for entity_type in ("field_definition", "variable", "event_type"):
        assert f"`{entity_type}`" in text, entity_type
