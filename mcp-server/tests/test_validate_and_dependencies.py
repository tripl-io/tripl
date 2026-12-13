"""validate_payloads and get_dependencies end to end: in-memory MCP session, respx API."""

from __future__ import annotations

import json
from typing import Any

import httpx
import respx

from tests.conftest import API_BASE, STDIO_KEY
from tests.test_tools_e2e import call_tool
from tripl_mcp.runtime import Runtime
from tripl_mcp.tools._common import (
    DEPENDENCY_EDGE_LIMIT,
    MAX_VALIDATE_BYTES,
    MAX_VALIDATE_PAYLOADS,
)

VALIDATE = f"{API_BASE}/projects/demo/plan/validate"
DEPS = f"{API_BASE}/projects/demo/dependencies"
UUID = "11111111-1111-1111-1111-111111111111"
ANSWER = {
    "items": [
        {
            "ref": "i0",
            "status": "error",
            "event_id": None,
            "identity": "signup",
            "findings": [
                {
                    "code": "unknown_event",
                    "severity": "error",
                    "field": None,
                    "message": "no such event",
                    "rule": None,
                }
            ],
        }
    ],
    "summary": {"ok": 0, "warnings": 0, "errors": 1},
    "plan": {"revision": 3, "plan_hash": "h", "created_at": "t", "merged_with_main": None},
}


def _sent(route: respx.Route) -> dict[str, Any]:
    body: dict[str, Any] = json.loads(route.calls.last.request.content)
    return body


@respx.mock
async def test_validate_posts_items_with_complete_true_and_returns_findings_unchanged(
    stdio_runtime: Runtime,
) -> None:
    route = respx.post(VALIDATE).mock(return_value=httpx.Response(200, json=ANSWER))
    is_error, text = await call_tool(
        "validate_payloads",
        {"slug": "demo", "payloads": [{"ref": "i0", "name": "signup", "fields": {"a": "1"}}]},
    )
    assert not is_error
    assert json.loads(text) == ANSWER
    assert _sent(route) == {
        "items": [{"complete": True, "ref": "i0", "name": "signup", "fields": {"a": "1"}}]
    }
    request = route.calls.last.request
    assert request.headers["authorization"] == f"Bearer {STDIO_KEY}"
    assert not request.url.params


@respx.mock
async def test_validate_forwards_options_and_complete_overrides(
    stdio_runtime: Runtime,
) -> None:
    route = respx.post(VALIDATE).mock(return_value=httpx.Response(200, json=ANSWER))
    is_error, _ = await call_tool(
        "validate_payloads",
        {
            "slug": "demo",
            "payloads": [{"name": "a"}, {"name": "b", "complete": True}],
            "branch_id": UUID,
            "strict": True,
            "merge_with_main": True,
            "complete": False,
        },
    )
    assert not is_error
    params = route.calls.last.request.url.params
    assert params["branch"] == UUID
    assert params["merge_with_main"] == "true"
    assert "revision" not in params
    body = _sent(route)
    assert body["strict"] is True
    assert [item["complete"] for item in body["items"]] == [False, True]

    await call_tool(
        "validate_payloads", {"slug": "demo", "payloads": [{"name": "a"}], "revision_id": UUID}
    )
    assert route.calls.last.request.url.params["revision"] == UUID


@respx.mock
async def test_validate_refuses_bad_batches_before_any_request(stdio_runtime: Runtime) -> None:
    route = respx.post(VALIDATE).mock(return_value=httpx.Response(200, json=ANSWER))
    secret = "s" * 6000
    bad: list[tuple[list[Any], str]] = [
        ([], "empty"),
        (["x"], "valid dictionary"),
        ([{"name": "a", "email": "x@y.z"}], "email"),
        ([{"name": "a"}] * (MAX_VALIDATE_PAYLOADS + 1), "at most"),
        ([{"name": "a", "properties": {"k": secret}}] * 40, "bytes"),
    ]
    for payloads, needle in bad:
        is_error, text = await call_tool(
            "validate_payloads", {"slug": "demo", "payloads": payloads}
        )
        assert is_error, needle
        assert needle in text
        assert secret not in text
    assert route.call_count == 0
    assert 40 * len(secret) > MAX_VALIDATE_BYTES


@respx.mock
async def test_validate_cuts_an_echoed_unknown_key(stdio_runtime: Runtime) -> None:
    route = respx.post(VALIDATE).mock(return_value=httpx.Response(200, json=ANSWER))
    is_error, text = await call_tool(
        "validate_payloads", {"slug": "demo", "payloads": [{"k" * 500: 1}]}
    )
    assert is_error
    assert "k" * 61 not in text
    assert route.call_count == 0


@respx.mock
async def test_validate_passes_the_routes_conflict_error_through(
    stdio_runtime: Runtime,
) -> None:
    respx.post(VALIDATE).mock(
        return_value=httpx.Response(400, json={"detail": "branch and revision are exclusive"})
    )
    is_error, text = await call_tool(
        "validate_payloads",
        {"slug": "demo", "payloads": [{"name": "a"}], "branch_id": UUID, "revision_id": UUID},
    )
    assert is_error
    assert "exclusive" in text


@respx.mock
async def test_get_dependencies_sends_entity_depth_and_branch(stdio_runtime: Runtime) -> None:
    answer = {
        "entity": {"kind": "variable", "id": UUID, "name": "plan", "exists": True},
        "upstream": [],
        "downstream": [],
        "counts_by_kind": {},
        "possible_counts_by_kind": {},
    }
    route = respx.get(DEPS).mock(return_value=httpx.Response(200, json=answer))
    is_error, text = await call_tool(
        "get_dependencies",
        {"slug": "demo", "kind": "variable", "entity_id": UUID, "depth": 2, "branch_id": UUID},
    )
    assert not is_error
    assert json.loads(text) == answer
    request = route.calls.last.request
    assert request.url.params["entity"] == f"variable:{UUID}"
    assert request.url.params["depth"] == "2"
    assert request.url.params["branch"] == UUID
    assert request.headers["authorization"] == f"Bearer {STDIO_KEY}"

    await call_tool("get_dependencies", {"slug": "demo", "kind": "event", "entity_id": UUID})
    assert "depth" not in route.calls.last.request.url.params
    assert "branch" not in route.calls.last.request.url.params


@respx.mock
async def test_get_dependencies_caps_edges_and_keeps_counts(stdio_runtime: Runtime) -> None:
    edges = [
        {"kind": "metric", "id": UUID, "name": f"m{i}", "relation": "r", "certainty": "direct"}
        for i in range(150)
    ]
    answer = {
        "entity": {"kind": "event", "id": UUID, "name": "e", "exists": True},
        "upstream": edges[:3],
        "downstream": edges,
        "counts_by_kind": {"metric": 150},
        "possible_counts_by_kind": {},
    }
    respx.get(DEPS).mock(return_value=httpx.Response(200, json=answer))
    is_error, text = await call_tool(
        "get_dependencies", {"slug": "demo", "kind": "event", "entity_id": UUID}
    )
    assert not is_error
    data = json.loads(text)
    assert len(data["downstream"]) == DEPENDENCY_EDGE_LIMIT
    assert data["downstream"][0]["name"] == "m0"
    assert data["downstream_dropped"] == 50
    assert "upstream_dropped" not in data
    assert data["counts_by_kind"] == {"metric": 150}
    assert "note" in data


@respx.mock
async def test_get_dependencies_passes_exists_false_through(stdio_runtime: Runtime) -> None:
    answer = {
        "entity": {"kind": "event", "id": UUID, "name": None, "exists": False},
        "upstream": [],
        "downstream": [],
        "counts_by_kind": {},
        "possible_counts_by_kind": {},
    }
    respx.get(DEPS).mock(return_value=httpx.Response(200, json=answer))
    is_error, text = await call_tool(
        "get_dependencies", {"slug": "demo", "kind": "event", "entity_id": UUID}
    )
    assert not is_error
    assert json.loads(text)["entity"]["exists"] is False


@respx.mock
async def test_a_slug_that_climbs_out_of_the_project_is_refused_with_no_request(
    stdio_runtime: Runtime,
) -> None:
    anything = respx.route().mock(return_value=httpx.Response(200, json={}))
    for name, args in (
        ("validate_payloads", {"payloads": [{"name": "a"}]}),
        ("get_dependencies", {"kind": "event", "entity_id": UUID}),
    ):
        is_error, _ = await call_tool(name, {"slug": "a/../b", **args})
        assert is_error, name
    assert anything.call_count == 0


async def test_an_unknown_kind_is_refused_by_the_schema(stdio_runtime: Runtime) -> None:
    is_error, _ = await call_tool(
        "get_dependencies", {"slug": "demo", "kind": "table", "entity_id": UUID}
    )
    assert is_error


@respx.mock
async def test_an_item_over_the_routes_bounds_is_refused_with_no_request(
    stdio_runtime: Runtime,
) -> None:
    anything = respx.route().mock(return_value=httpx.Response(200, json=ANSWER))
    bad_items = (
        {"fields": {"a": "x" * 2001}},
        {"fields": {"a": {"nested": 1}}},
        {"name": "n" * 501},
        {"event_type": "t" * 101},
        {"ref": "r" * 1001},
        {"fields": {f"k{i}": "v" for i in range(201)}},
        {"properties": {"k" * 256: 1}},
    )
    for bad in bad_items:
        is_error, text = await call_tool(
            "validate_payloads", {"slug": "demo", "payloads": [{"name": "ok"}, bad]}
        )
        assert is_error, bad
        assert "payloads[1]" in text, bad
    assert anything.call_count == 0
