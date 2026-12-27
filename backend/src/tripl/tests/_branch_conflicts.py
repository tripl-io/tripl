"""The two sides of a branch conflict, per plan entity."""

from __future__ import annotations

import copy
from typing import Any

from tripl.services.plan.plan_branch_conflicts import merge_refusals
from tripl.services.plan.plan_branch_three_way import plan_three_way


def _event(
    id_: str, name: str, *, et: str = "track", origin: str | None = None, **fields: Any
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": id_,
        "event_type_id": f"et-{et}",
        "event_type_name": et,
        "name": name,
        "title": "",
        "source_name": None,
        "description": "",
        "order": 0,
        "status": "draft",
        "sunset_at": None,
        "superseded_by": None,
        "owner_id": None,
        "reviewed": False,
        "metric_breakdown_columns": [],
        "field_values": [],
        "meta_values": [],
        "tags": [],
        "photos": [],
    }
    if origin is not None:
        item["origin_id"] = origin
    item.update(fields)
    return item


def _field(id_: str, name: str, **fields: Any) -> dict[str, Any]:
    return {
        "id": id_,
        "name": name,
        "display_name": name.title(),
        "field_type": "string",
        "is_required": False,
        "enum_options": None,
        "description": "",
        "order": 0,
        "sensitivity": "none",
        "contract_required_max_null_rate": None,
        "contract_regex": None,
        "contract_min_value": None,
        "contract_max_value": None,
        "contract_max_bad_rate": 0.0,
        **fields,
    }


def _payload() -> dict[str, Any]:
    """Main at the cut: two event types, one event, one of everything else."""
    return {
        "snapshot_version": 2,
        "event_types": [
            {
                "id": "et-track",
                "name": "track",
                "display_name": "Track",
                "description": "",
                "color": "#111111",
                "order": 0,
                "field_definitions": [_field("fd-name", "name")],
            },
            {
                "id": "et-screen",
                "name": "screen",
                "display_name": "Screen",
                "description": "",
                "color": "#222222",
                "order": 1,
                "field_definitions": [_field("fd-id", "id")],
            },
        ],
        "events": [_event("ev-1", "purchase")],
        "variables": [
            {
                "id": "var-1",
                "name": "currency",
                "source_name": "S1",
                "variable_type": "string",
                "description": "",
                "allowed_values": [],
                "bindings": [],
                "excluded_from_scans": False,
                "event_value_overrides": [],
            }
        ],
        "meta_fields": [
            {
                "id": "mf-1",
                "name": "team",
                "display_name": "Team",
                "field_type": "string",
                "is_required": False,
                "allow_multiple": False,
                "enum_options": None,
                "default_value": None,
                "link_template": None,
                "order": 0,
                "sensitivity": "none",
            }
        ],
        "relations": [
            {
                "id": "rel-1",
                "source_event_type_id": "et-track",
                "source_event_type_name": "track",
                "target_event_type_id": "et-screen",
                "target_event_type_name": "screen",
                "source_field_name": "name",
                "target_field_name": "id",
                "relation_type": "belongs_to",
                "description": "",
            }
        ],
    }


def _branch_of(base: dict[str, Any]) -> dict[str, Any]:
    """The branch's deep copy: fresh ids, events and relations linked by origin."""
    branch = copy.deepcopy(base)
    for event_type in branch["event_types"]:
        event_type["id"] = f"b-{event_type['id']}"
        for fd in event_type["field_definitions"]:
            fd["id"] = f"b-{fd['id']}"
    for key in ("events", "relations"):
        for item in branch[key]:
            item["origin_id"] = item["id"]
            item["id"] = f"b-{item['id']}"
    for key in ("variables", "meta_fields"):
        for item in branch[key]:
            item["id"] = f"b-{item['id']}"
    return branch


def _sides() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    base = _payload()
    return base, copy.deepcopy(base), _branch_of(base)


def detect_field_conflicts(
    base: dict[str, Any], main: dict[str, Any], branch: dict[str, Any], *, origins_complete: bool
) -> list[dict[str, Any]]:
    """Every conflict row of the three sides while nothing is chosen."""
    return plan_three_way(base, main, branch, origins_complete=origins_complete).rows


def _refused(
    base: dict[str, Any],
    main: dict[str, Any],
    branch: dict[str, Any],
    *,
    origins_complete: bool = True,
) -> list[dict[str, Any]]:
    """Every entity that stops the merge while nothing is chosen."""
    plan = plan_three_way(base, main, branch, origins_complete=origins_complete)
    found = [*plan.unresolved, *merge_refusals(plan)]
    keys = dict.fromkeys((row["entity_type"], row["name"]) for row in found)
    return [{"entity_type": entity_type, "name": name} for entity_type, name in keys]
