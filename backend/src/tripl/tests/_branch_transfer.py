"""Plan rows on a branch, and moving them between branches."""

from __future__ import annotations

import copy
import uuid
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_meta_value import EventMetaValue
from tripl.models.event_tag import EventTag
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.meta_field_definition import MetaFieldDefinition
from tripl.services.plan.plan_branch_transfer_deps import (
    Unit,
)
from tripl.services.plan.plan_revision_service import with_snapshot_defaults
from tripl.tests._branch_update import (
    _url,
)
from tripl.tests.conftest import TestSessionLocal


def _ref(entity_type: str, name: str, parent: str | None = None) -> dict[str, Any]:
    return {"entity_type": entity_type, "name": name, "parent": parent}


async def _branch(client: AsyncClient, slug: str, name: str) -> str:
    resp = await client.post(f"/api/v1/projects/{slug}/branches", json={"name": name})
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def _transfer(
    client: AsyncClient,
    slug: str,
    source: str,
    target: str | None,
    mode: str,
    *entries: dict[str, Any],
    dry_run: bool = False,
) -> Any:
    return await client.post(
        _url(slug, source, "transfer"),
        json={
            "target_branch_id": target,
            "mode": mode,
            "dry_run": dry_run,
            "entries": list(entries),
        },
    )


async def _rows(client: AsyncClient, slug: str, branch_id: str) -> set[tuple[str, str, str]]:
    diff = (await client.get(_url(slug, branch_id, "diff"))).json()
    return {(e["entity_type"], e["kind"], e["name"]) for e in diff["entries"]}


async def _add_field(branch_id: str, name: str, *, event_type: str = "track") -> uuid.UUID:
    async with TestSessionLocal() as session:
        track = await session.scalar(
            select(EventType).where(
                EventType.branch_id == uuid.UUID(branch_id), EventType.name == event_type
            )
        )
        assert track is not None
        field = FieldDefinition(
            event_type_id=track.id,
            name=name,
            display_name=name.title(),
            field_type="string",
            sensitivity="none",
        )
        session.add(field)
        await session.commit()
        return field.id


async def _add_event(
    project_id: uuid.UUID,
    branch_id: str,
    name: str,
    *,
    values: dict[str, str] | None = None,
    meta: dict[str, str] | None = None,
    tags: tuple[str, ...] = (),
    superseded_by: uuid.UUID | None = None,
) -> uuid.UUID:
    branch = uuid.UUID(branch_id)
    async with TestSessionLocal() as session:
        track = await session.scalar(
            select(EventType).where(EventType.branch_id == branch, EventType.name == "track")
        )
        assert track is not None
        event = Event(
            project_id=project_id,
            branch_id=branch,
            event_type_id=track.id,
            name=name,
            superseded_by_event_id=superseded_by,
        )
        session.add(event)
        await session.flush()
        for field_name, value in (values or {}).items():
            field = await session.scalar(
                select(FieldDefinition).where(
                    FieldDefinition.event_type_id == track.id, FieldDefinition.name == field_name
                )
            )
            assert field is not None
            session.add(
                EventFieldValue(
                    event_id=event.id, field_definition_id=field.id, value=value, is_authored=True
                )
            )
        for meta_name, value in (meta or {}).items():
            meta_field = await session.scalar(
                select(MetaFieldDefinition).where(
                    MetaFieldDefinition.branch_id == branch, MetaFieldDefinition.name == meta_name
                )
            )
            assert meta_field is not None
            session.add(
                EventMetaValue(
                    event_id=event.id, meta_field_definition_id=meta_field.id, value=value
                )
            )
        for tag in tags:
            session.add(EventTag(event_id=event.id, name=tag))
        await session.commit()
        return event.id


def _fd(name: str, side: str = "m", **fields: Any) -> dict[str, Any]:
    return {
        "id": f"{side}-fd-{name}",
        "name": name,
        "display_name": name,
        "field_type": "string",
        "is_required": False,
        "enum_options": None,
        "description": None,
        "order": 0,
        "sensitivity": "none",
        "contract_required_max_null_rate": None,
        "contract_regex": None,
        "contract_min_value": None,
        "contract_max_value": None,
        "contract_max_bad_rate": 0.0,
        **fields,
    }


def _et(name: str, *fds: dict[str, Any], side: str = "m") -> dict[str, Any]:
    return {
        "id": f"{side}-et-{name}",
        "name": name,
        "display_name": name,
        "description": None,
        "color": None,
        "order": 0,
        "field_definitions": list(fds),
    }


def _ev(
    name: str,
    *,
    et: str = "track",
    side: str = "m",
    origin: str | None = None,
    values: dict[str, str] | None = None,
    **fields: Any,
) -> dict[str, Any]:
    item = {
        "id": f"{side}-ev-{name}",
        "event_type_id": f"{side}-et-{et}",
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
        "required_presence_threshold": None,
        "field_values": [
            {"field_name": key, "value": value, "is_authored": True}
            for key, value in sorted((values or {}).items())
        ],
        "meta_values": [],
        "tags": [],
        "photos": [],
        **fields,
    }
    if origin is not None:
        item["origin_id"] = origin
    return item


def _var(name: str, side: str = "m", **fields: Any) -> dict[str, Any]:
    return {
        "id": f"{side}-var-{name}",
        "name": name,
        "source_name": None,
        "variable_type": "string",
        "description": "",
        "allowed_values": [],
        "bindings": [],
        "excluded_from_scans": False,
        "json_schema": None,
        "event_value_overrides": [],
        **fields,
    }


def _mf(name: str, side: str = "m") -> dict[str, Any]:
    return {
        "id": f"{side}-mf-{name}",
        "name": name,
        "display_name": name,
        "field_type": "string",
        "is_required": False,
        "allow_multiple": False,
        "enum_options": None,
        "default_value": None,
        "link_template": None,
        "order": 0,
        "sensitivity": "none",
    }


def _plan(
    event_types: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
    variables: list[dict[str, Any]] | None = None,
    meta_fields: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return with_snapshot_defaults(
        {
            "snapshot_version": 2,
            "event_types": event_types or [],
            "events": events or [],
            "variables": variables or [],
            "meta_fields": meta_fields or [],
            "relations": [],
        }
    )


def _copy(base: dict[str, Any], side: str) -> dict[str, Any]:
    """A branch's deep copy of ``base``: own ids, events naming main's as origin."""
    out = copy.deepcopy(base)
    for et in out["event_types"]:
        et["id"] = et["id"].replace("m-", f"{side}-", 1)
        for fd in et["field_definitions"]:
            fd["id"] = fd["id"].replace("m-", f"{side}-", 1)
    for event in out["events"]:
        event["origin_id"] = event["id"]
        event["id"] = event["id"].replace("m-", f"{side}-", 1)
    for variable in out["variables"]:
        variable["id"] = variable["id"].replace("m-", f"{side}-", 1)
    for meta in out["meta_fields"]:
        meta["id"] = meta["id"].replace("m-", f"{side}-", 1)
    return out


def _pick(units: list[Unit], entity_type: str, name: str) -> Unit:
    return next(u for u in units if u.entity_type == entity_type and u.entries[0].name == name)


def _names(pairs: list[tuple[Unit, str]]) -> dict[tuple[str, str], str]:
    return {(unit.entity_type, unit.entries[0].name): why for unit, why in pairs}
