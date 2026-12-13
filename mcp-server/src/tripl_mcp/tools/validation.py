"""Plan validation tool: check sample payloads against the plan (read-only)."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from tripl_cli.api import plan_validation, send

from tripl_mcp.runtime import client_for
from tripl_mcp.tools._common import MAX_VALIDATE_BYTES, MAX_VALIDATE_PAYLOADS, READ_ONLY

# An unknown key is echoed back so the caller can fix it, but cut so a hostile
# or huge key cannot fill the error.
_KEY_ECHO = 60

# The route's bound on ``ref`` (PlanValidationItemIn); the CLI does not mirror it.
REF_MAX_LENGTH = 1000


def _check_bounds(index: int, item: dict[str, Any]) -> None:
    """Mirror the route's per-item bounds: one bad item would make it answer 422 for the batch."""
    where = f"payloads[{index}]"
    for key, limit in (
        ("name", plan_validation.NAME_MAX_LENGTH),
        ("event_type", plan_validation.EVENT_TYPE_MAX_LENGTH),
        ("ref", REF_MAX_LENGTH),
    ):
        value = item.get(key)
        if isinstance(value, str) and len(value) > limit:
            raise ToolError(f"{where}.{key} is over {limit} characters.")
    for key in ("fields", "properties"):
        mapping = item.get(key)
        if mapping is None:
            continue
        if not isinstance(mapping, dict):
            raise ToolError(f"{where}.{key} must be an object.")
        if len(mapping) > plan_validation.MAX_FIELDS:
            raise ToolError(f"{where}.{key} has over {plan_validation.MAX_FIELDS} entries.")
        for name, value in mapping.items():
            label = f"{where}.{key}[{str(name)[:_KEY_ECHO]!r}]"
            if not name or len(name) > plan_validation.FIELD_KEY_MAX_LENGTH:
                raise ToolError(
                    f"{where}.{key} has a key that is empty or over "
                    f"{plan_validation.FIELD_KEY_MAX_LENGTH} characters."
                )
            if key == "fields":
                if isinstance(value, (dict, list)):
                    raise ToolError(f"{label} must be a string, number, boolean or null.")
                if isinstance(value, str) and len(value) > plan_validation.FIELD_VALUE_MAX_LENGTH:
                    raise ToolError(
                        f"{label} is over {plan_validation.FIELD_VALUE_MAX_LENGTH} characters."
                    )


def _check_payloads(payloads: list[dict[str, Any]]) -> None:
    """Refuse a batch the route would misread or the caps rule out, before any request."""
    if not payloads:
        raise ToolError("payloads is empty: pass at least one item.")
    if len(payloads) > MAX_VALIDATE_PAYLOADS:
        raise ToolError(
            f"payloads has {len(payloads)} items; at most {MAX_VALIDATE_PAYLOADS} per call. "
            "Split the batch."
        )
    for index, item in enumerate(payloads):
        if not isinstance(item, dict):
            raise ToolError(f"payloads[{index}] is not an object.")
        # The route ignores keys it does not know, so a raw payload would come
        # back as a verdict on an empty call: "ok" for the wrong reason.
        unknown = sorted(key for key in item if key not in plan_validation.ITEM_KEYS)
        if unknown:
            raise ToolError(
                f"payloads[{index}] has the key {unknown[0][:_KEY_ECHO]!r}, which is not "
                f"an item key. Allowed: {', '.join(sorted(plan_validation.ITEM_KEYS))}. "
                "Put event properties under 'fields' or 'properties'."
            )
        _check_bounds(index, item)
    size = plan_validation.encoded_size(payloads)
    if size > MAX_VALIDATE_BYTES:
        raise ToolError(
            f"payloads total {size} bytes; at most {MAX_VALIDATE_BYTES} per call. "
            "Send fewer or smaller items."
        )


async def validate_payloads(
    slug: str,
    payloads: list[dict[str, Any]],
    ctx: Context,
    branch_id: str | None = None,
    revision_id: str | None = None,
    merge_with_main: bool = False,
    strict: bool = False,
    complete: bool = True,
) -> Any:
    _check_payloads(payloads)
    items = [{"complete": complete, **item} for item in payloads]
    client = client_for(ctx)
    return await send(
        client,
        plan_validation.validate(
            slug,
            items,
            branch=branch_id,
            revision=revision_id,
            strict=strict,
            merge_with_main=merge_with_main,
            timeout=plan_validation.MERGE_TIMEOUT_SECONDS if merge_with_main else None,
        ),
    )


def register(mcp: MCPServer) -> None:
    mcp.tool(
        name="validate_payloads",
        annotations=READ_ONLY,
        description=(
            "Check sample event payloads against the tracking plan and return the "
            "route's findings unchanged. Read-only: nothing is stored. Each item of "
            "payloads is an object with the keys ref, event_type, name, fields, "
            "properties and complete; any other key is refused (put the event's "
            "properties under 'fields' or 'properties'). 'complete' (default true, "
            "set by the complete argument; an item's own value wins) says the item "
            "lists every property the call sends, so a missing required one is a "
            f"finding. At most {MAX_VALIDATE_PAYLOADS} items and {MAX_VALIDATE_BYTES} "
            "bytes in total per call. The answer has items (one per payload: ref, "
            "status, event_id, identity, findings with code, severity, field, "
            "message, rule), summary (ok, warnings, errors) and plan (which "
            "revision judged them). Validates against the live main plan unless "
            "branch_id (a plan branch) or revision_id (a stored plan revision) is "
            "given; those two do not combine, and revision_id does not combine with "
            "merge_with_main. merge_with_main with a branch judges the calls "
            "against the branch merged into main as main is now. strict also notes "
            "values set at runtime as info findings. Requires a tk_r_ or tk_w_ key."
        ),
    )(validate_payloads)
