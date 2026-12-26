"""Tracking-plan snapshot + diff service.

build_plan_snapshot constructs a deterministic JSON payload of the entire
project schema. ``compute_plan_diff_entries`` compares two payloads and returns
a flat list of added, removed and changed records. Events and relations are
paired by origin id first and by natural key second. Other entities are paired
by natural key, so a row that was deleted and recreated still aligns.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from fastapi import HTTPException
from sqlalchemy import ColumnElement, Integer, func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from tripl.models.event import Event
from tripl.models.event_photo import EventPhoto
from tripl.models.event_photo_comment import EventPhotoComment
from tripl.models.event_type import EventType
from tripl.models.event_type_relation import EventTypeRelation
from tripl.models.meta_field_definition import MetaFieldDefinition
from tripl.models.plan_branch import BranchKind, PlanBranch
from tripl.models.plan_revision import PlanRevision
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import (
    VariableEventValueOverride,
    copy_override_values,
)
from tripl.schemas.plan_revision import (
    PlanChangelog,
    PlanDiff,
    PlanDiffEntry,
    PlanFieldChange,
    PlanRevisionCreate,
    PlanRevisionDetail,
    PlanRevisionList,
    PlanRevisionSummary,
    PlanValueChange,
)
from tripl.services.plan.origin_pairing import pair_rows, snapshot_id, snapshot_ref
from tripl.services.plan.plan_branch_lookup import _begin_consistent_read
from tripl.services.plan.plan_changelog import build_changelog, render_markdown
from tripl.services.plan.plan_diff_housekeeping import note_references
from tripl.services.plan.plan_entity_columns import DIFF_KEYS, serialize
from tripl.services.projects.project_lookup import resolve_project

PLAN_REVISIONS_DEFAULT_LIMIT = 50
PLAN_SNAPSHOT_VERSION = 2


def _snapshot_fingerprint(value: str | uuid.UUID | None) -> str | None:
    if value is None:
        return None
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def _sanitize_public_value(value: Any, *, key: str | None = None) -> Any:
    """Redact internal merge fingerprints from API and diff payloads."""
    if key is not None and key.endswith("_fingerprint"):
        return None if value is None else "<redacted>"
    if isinstance(value, dict):
        return {
            item_key: _sanitize_public_value(item, key=item_key) for item_key, item in value.items()
        }
    if isinstance(value, list):
        return [_sanitize_public_value(item) for item in value]
    return value


def _public_snapshot_payload(payload: dict[str, Any]) -> dict[str, Any]:
    sanitized = _sanitize_public_value(payload)
    assert isinstance(sanitized, dict)
    return sanitized


def _approval_relevant_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Return ``payload`` stripped of ``origin_id``s and photo comments for plan hashing.

    Keeps attachments themselves (which are plan content) while excluding
    discussion comments and branch-copy bookkeeping. Projected here so stored
    revisions and diffs retain full comment threads.
    """
    payload = _without_origin_ids(payload)
    events = payload.get("events")
    if not isinstance(events, list):
        return payload
    projected: list[Any] = []
    for event in events:
        photos = event.get("photos") if isinstance(event, dict) else None
        if not isinstance(photos, list):
            projected.append(event)
            continue
        projected.append({**event, "photos": photos_without_comments(photos)})
    return {**payload, "events": projected}


def _without_origin_ids(payload: dict[str, Any]) -> dict[str, Any]:
    """Return ``payload`` without ``origin_id`` bookkeeping fields on events and relations.

    ``origin_id`` records which main row a copy came from. It is not plan content,
    so hashing it would void approvals when only that link is written or changed.
    """
    projected = payload
    for key in _ORIGIN_CARRYING_SETS:
        items = projected.get(key)
        if not isinstance(items, list) or not any(
            isinstance(item, dict) and "origin_id" in item for item in items
        ):
            continue
        projected = {
            **projected,
            key: [
                {k: v for k, v in item.items() if k != "origin_id"}
                if isinstance(item, dict)
                else item
                for item in items
            ],
        }
    return projected


# The snapshot sets whose entries can carry an ``origin_id``.
_ORIGIN_CARRYING_SETS = ("events", "relations")


def photos_without_comments(photos: list[Any]) -> list[Any]:
    """Strip ``comments`` from snapshot photos and re-sort by canonical JSON.

    Re-sorting after stripping prevents comment text from affecting attachment
    order. Shared by approval hashing and merge conflict comparison.
    """
    stripped = [
        {key: value for key, value in photo.items() if key != "comments"}
        if isinstance(photo, dict)
        else photo
        for photo in photos
    ]
    stripped.sort(
        key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":"), default=str)
    )
    return stripped


def plan_snapshot_hash(payload: dict[str, Any]) -> str:
    """Stable SHA-256 of plan content for approval freshness, validation and concurrency checks.

    Hashes ``_approval_relevant_payload`` so photo comments and ``origin_id``s
    do not change the digest.
    """
    canonical = json.dumps(
        _approval_relevant_payload(payload), sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _meta_value_order(member: dict[str, Any]) -> tuple[str, str]:
    """Sort key ``(meta_field_name, value)`` for deterministic ``meta_values`` order.

    Secondary sorting by value keeps multi-value meta fields
    (``allow_multiple``) deterministic regardless of DB return order.
    """
    return (str(member.get("meta_field_name", "")), str(member.get("value", "")))


async def build_plan_snapshot(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Construct a deterministic JSON snapshot of the project schema.

    Scoped to a single branch. When ``branch_id`` is omitted, the project's main
    branch (the live plan) is used.
    """
    if branch_id is None:
        branch_id = await session.scalar(
            select(PlanBranch.id).where(
                PlanBranch.project_id == project_id,
                PlanBranch.kind == BranchKind.main.value,
            )
        )

    event_types_rows = (
        (
            await session.execute(
                select(EventType)
                .where(EventType.project_id == project_id, EventType.branch_id == branch_id)
                .options(selectinload(EventType.field_definitions))
                .execution_options(populate_existing=True)
                .order_by(EventType.name)
            )
        )
        .scalars()
        .all()
    )

    event_type_name_by_id: dict[uuid.UUID, str] = {et.id: et.name for et in event_types_rows}
    field_name_by_id = {
        fd.id: fd.name for event_type in event_types_rows for fd in event_type.field_definitions
    }

    event_types: list[dict[str, Any]] = []
    for et in event_types_rows:
        fds = sorted(et.field_definitions, key=lambda fd: fd.name)
        event_types.append(
            {
                "id": str(et.id),
                **serialize("event_type", et),
                "field_definitions": [
                    {"id": str(fd.id), **serialize("field_definition", fd)} for fd in fds
                ],
            }
        )

    events_rows = (
        (
            await session.execute(
                select(Event)
                .where(Event.project_id == project_id, Event.branch_id == branch_id)
                .options(
                    selectinload(Event.field_values),
                    selectinload(Event.meta_values),
                    selectinload(Event.tags),
                )
                .execution_options(populate_existing=True)
                .order_by(Event.name)
            )
        )
        .scalars()
        .all()
    )
    variables_rows = (
        (
            await session.execute(
                select(Variable)
                .where(Variable.project_id == project_id, Variable.branch_id == branch_id)
                .order_by(Variable.name)
            )
        )
        .scalars()
        .all()
    )
    event_key_by_id = {
        ev.id: (event_type_name_by_id.get(ev.event_type_id, ""), ev.name) for ev in events_rows
    }
    override_rows = (
        (
            await session.execute(
                select(VariableEventValueOverride).where(
                    VariableEventValueOverride.project_id == project_id,
                    VariableEventValueOverride.branch_id == branch_id,
                )
            )
        )
        .scalars()
        .all()
    )
    overrides_by_variable: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for override in override_rows:
        event_key = event_key_by_id.get(override.event_id)
        if event_key is None:
            continue
        event_type_name, event_name = event_key
        overrides_by_variable.setdefault(override.variable_id, []).append(
            {
                "event_type_name": event_type_name,
                "event_name": event_name,
                "values": copy_override_values(override.values),
                "required": override.required,
            }
        )
    for variable_overrides in overrides_by_variable.values():
        # Values break the tie between two namesake events, so equal content
        # lists in one order however the database returned the rows — a base
        # and a branch holding the same overrides compare equal.
        variable_overrides.sort(
            key=lambda override: (
                override["event_type_name"],
                override["event_name"],
                json.dumps(override["values"], default=str),
                override["required"],
            )
        )

    variables = [
        {
            "id": str(v.id),
            **serialize("variable", v),
            "event_value_overrides": overrides_by_variable.get(v.id, []),
        }
        for v in variables_rows
    ]

    meta_fields_rows = (
        (
            await session.execute(
                select(MetaFieldDefinition)
                .where(
                    MetaFieldDefinition.project_id == project_id,
                    MetaFieldDefinition.branch_id == branch_id,
                )
                .order_by(MetaFieldDefinition.name)
            )
        )
        .scalars()
        .all()
    )
    meta_fields = [{"id": str(mf.id), **serialize("meta_field", mf)} for mf in meta_fields_rows]
    meta_field_name_by_id = {mf.id: mf.name for mf in meta_fields_rows}

    event_ids = [event.id for event in events_rows]
    photos_by_event: dict[uuid.UUID, list[EventPhoto]] = {}
    comments_by_photo: dict[uuid.UUID, list[EventPhotoComment]] = {}
    if event_ids:
        photo_rows = list(
            (await session.execute(select(EventPhoto).where(EventPhoto.event_id.in_(event_ids))))
            .scalars()
            .all()
        )
        for photo in photo_rows:
            photos_by_event.setdefault(photo.event_id, []).append(photo)
        if photo_rows:
            comment_rows = list(
                (
                    await session.execute(
                        select(EventPhotoComment).where(
                            EventPhotoComment.photo_id.in_([photo.id for photo in photo_rows])
                        )
                    )
                )
                .scalars()
                .all()
            )
            for comment in comment_rows:
                # The query is keyed on photo_id, so an event-anchored comment
                # cannot appear here — and must not: the event discussion is
                # deliberately outside the snapshot.
                if comment.photo_id is None:
                    continue
                comments_by_photo.setdefault(comment.photo_id, []).append(comment)

    def serialize_comments(photo_id: uuid.UUID) -> list[dict[str, Any]]:
        rows = comments_by_photo.get(photo_id, [])
        children: dict[uuid.UUID | None, list[EventPhotoComment]] = {}
        for row in rows:
            children.setdefault(row.parent_id, []).append(row)

        def walk(parent_id: uuid.UUID | None) -> list[dict[str, Any]]:
            serialized = [
                {
                    "user_fingerprint": _snapshot_fingerprint(row.user_id),
                    "body_fingerprint": _snapshot_fingerprint(row.body),
                    "replies": walk(row.id),
                }
                for row in children.get(parent_id, [])
            ]
            return sorted(
                serialized,
                key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":")),
            )

        return walk(None)

    def serialize_photos(event_id: uuid.UUID) -> list[dict[str, Any]]:
        serialized = [
            {
                "uploaded_by_user_fingerprint": _snapshot_fingerprint(photo.uploaded_by_user_id),
                "original_filename": photo.original_filename,
                "content_type": photo.content_type,
                "size_bytes": photo.size_bytes,
                "kind": photo.kind,
                "external_url": photo.external_url,
                "storage_backend": photo.storage_backend,
                "storage_key_fingerprint": _snapshot_fingerprint(photo.storage_key),
                "sort_order": photo.sort_order,
                "comments": serialize_comments(photo.id),
            }
            for photo in photos_by_event.get(event_id, [])
        ]
        return sorted(
            serialized,
            key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":")),
        )

    # Serialize ``superseded_by`` as ``"<type>.<name>"``, not as a UUID. Every branch
    # copy has its own id, so a UUID would read as a change in every branch diff.
    event_by_id = {ev.id: ev for ev in events_rows}

    def _superseded_key(ev: Event) -> str | None:
        if ev.superseded_by_event_id is None:
            return None
        successor = event_by_id.get(ev.superseded_by_event_id)
        if successor is None:
            return None
        return f"{event_type_name_by_id.get(successor.event_type_id, '')}.{successor.name}"

    events = [
        {
            "id": str(ev.id),
            "event_type_id": str(ev.event_type_id),
            "event_type_name": event_type_name_by_id.get(ev.event_type_id, ""),
            **serialize("event", ev),
            "superseded_by": _superseded_key(ev),
            "field_values": sorted(
                [
                    {
                        "field_name": field_name_by_id.get(value.field_definition_id, ""),
                        "value": value.value,
                        "is_authored": value.is_authored,
                    }
                    for value in ev.field_values
                ],
                key=lambda value: str(value["field_name"]),
            ),
            "meta_values": sorted(
                [
                    {
                        "meta_field_name": meta_field_name_by_id.get(
                            value.meta_field_definition_id, ""
                        ),
                        "value": value.value,
                    }
                    for value in ev.meta_values
                ],
                key=_meta_value_order,
            ),
            "tags": sorted(tag.name for tag in ev.tags),
            "photos": serialize_photos(ev.id),
            # Written only on branch copies: main snapshots and stored bases
            # carry no such key.
            **({"origin_id": str(ev.origin_id)} if ev.origin_id is not None else {}),
        }
        for ev in events_rows
    ]
    # The id breaks the tie between namesakes. The query orders by name alone, so
    # without it the database could reorder them and change the approval hash
    # with no edit.
    events.sort(key=lambda event: (event["event_type_name"], event["name"], event["id"]))

    relations_rows = (
        (
            await session.execute(
                select(EventTypeRelation)
                .where(
                    EventTypeRelation.project_id == project_id,
                    EventTypeRelation.branch_id == branch_id,
                )
                .options(
                    selectinload(EventTypeRelation.source_event_type),
                    selectinload(EventTypeRelation.target_event_type),
                    selectinload(EventTypeRelation.source_field),
                    selectinload(EventTypeRelation.target_field),
                )
            )
        )
        .scalars()
        .all()
    )
    relations = [
        {
            "id": str(rel.id),
            "source_event_type_id": str(rel.source_event_type_id),
            "source_event_type_name": rel.source_event_type.name,
            "target_event_type_id": str(rel.target_event_type_id),
            "target_event_type_name": rel.target_event_type.name,
            "source_field_name": rel.source_field.name,
            "target_field_name": rel.target_field.name,
            **serialize("relation", rel),
            **({"origin_id": str(rel.origin_id)} if rel.origin_id is not None else {}),
        }
        for rel in relations_rows
    ]
    relations.sort(
        key=lambda r: (
            r["source_event_type_name"],
            r["source_field_name"],
            r["target_event_type_name"],
            r["target_field_name"],
            r["id"],
        )
    )

    return {
        "snapshot_version": PLAN_SNAPSHOT_VERSION,
        "event_types": event_types,
        "events": events,
        "variables": variables,
        "meta_fields": meta_fields,
        "relations": relations,
    }


def _entity_counts(payload: dict[str, Any]) -> dict[str, int]:
    field_count = sum(
        len(et.get("field_definitions") or []) for et in payload.get("event_types", [])
    )
    return {
        "event_types": len(payload.get("event_types", [])),
        "fields": field_count,
        "events": len(payload.get("events", [])),
        "variables": len(payload.get("variables", [])),
        "meta_fields": len(payload.get("meta_fields", [])),
        "relations": len(payload.get("relations", [])),
    }


#: The snapshot's top-level lists, the ones ``_entity_counts`` takes ``len()``
#: of directly. Fields are not among them: they live inside each event type.
#: Fixed identifiers of ours, so formatting them into the SQL below is not
#: somewhere a request can reach.
_COUNTED_COLLECTIONS = ("event_types", "events", "variables", "meta_fields", "relations")

#: Count top-level snapshot JSON arrays in SQL so revision listings do not load
#: full ``payload`` blobs into Python. Supports PostgreSQL and SQLite; missing
#: keys return 0.
_ARRAY_LENGTH_SQL = {
    "postgresql": "COALESCE(json_array_length(plan_revisions.payload -> '{key}'), 0)",
    "sqlite": "COALESCE(json_array_length(plan_revisions.payload, '$.{key}'), 0)",
}

#: Fields are the one count that is not a top-level list: they live inside each
#: event type's ``field_definitions``, so summing them needs to walk the types.
_FIELD_COUNT_SQL = {
    "postgresql": (
        "(SELECT COALESCE(SUM(json_array_length(et.value -> 'field_definitions')), 0)"
        " FROM json_array_elements(plan_revisions.payload -> 'event_types') AS et(value))"
    ),
    "sqlite": (
        "(SELECT COALESCE(SUM(json_array_length(et.value, '$.field_definitions')), 0)"
        " FROM json_each(plan_revisions.payload, '$.event_types') AS et)"
    ),
}


def _entity_count_columns(dialect: str) -> list[ColumnElement[int]]:
    """The six ``entity_counts`` as columns, so the payload can stay in the DB."""
    array_length = _ARRAY_LENGTH_SQL[dialect]
    columns: list[ColumnElement[int]] = [
        literal_column(array_length.format(key=key), Integer).label(f"count_{key}")
        for key in _COUNTED_COLLECTIONS
    ]
    columns.append(literal_column(_FIELD_COUNT_SQL[dialect], Integer).label("count_fields"))
    return columns


def _summary_from_counted_row(row: Any) -> PlanRevisionSummary:
    """One list item from a row that carries counts instead of a payload."""
    return PlanRevisionSummary(
        id=row.id,
        project_id=row.project_id,
        summary=row.summary,
        created_at=row.created_at,
        created_by=row.created_by,
        kind=row.kind,
        branch_id=row.branch_id,
        entity_counts={
            "event_types": row.count_event_types,
            "fields": row.count_fields,
            "events": row.count_events,
            "variables": row.count_variables,
            "meta_fields": row.count_meta_fields,
            "relations": row.count_relations,
        },
    )


# Collection-valued change keys, mapped to the item fields that identify one
# member. An empty tuple marks a list of scalars, where the member IS its own
# key (tags, bindings, documented values). Diffing these by member — instead of
# comparing the whole list — is what turns two JSON dumps into
# "currency: USD → EUR".
_COLLECTION_ITEM_KEYS: dict[str, tuple[str, ...]] = {
    "field_values": ("field_name",),
    "meta_values": ("meta_field_name",),
    "event_value_overrides": ("event_type_name", "event_name"),
    "photos": ("original_filename",),
    "tags": (),
    "allowed_values": (),
    "bindings": (),
    "metric_breakdown_columns": (),
    "enum_options": (),
}


def _item_key_and_value(item: Any, key_fields: tuple[str, ...]) -> tuple[str, Any] | None:
    """Split one collection member into its natural key and its value.

    Returns None when the member doesn't match the collection's declared shape
    (a container where a scalar was expected, or a dict missing a key field);
    the caller then diffs the collection as a whole rather than inventing a key.
    """
    if not key_fields:
        if isinstance(item, (dict, list)):
            return None
        return str(item), item
    if not isinstance(item, dict) or any(field not in item for field in key_fields):
        return None
    key = ".".join(str(item[field]) for field in key_fields)
    value = {k: v for k, v in item.items() if k not in key_fields}
    # A member carrying a single attribute (a meta value's ``value``, an
    # override's ``values``) reads better unwrapped than as a one-key dict.
    if len(value) == 1:
        return key, next(iter(value.values()))
    return key, value


def _collection_item_changes(field: str, old_value: Any, new_value: Any) -> list[PlanValueChange]:
    """Return per-member diff items for a collection field, keyed by natural identity.

    Returns ``[]`` (falling back to whole-field before/after) for unknown fields,
    non-list values, malformed members, or duplicate keys within a side (such as
    photos sharing a filename).
    """
    key_fields = _COLLECTION_ITEM_KEYS.get(field)
    if key_fields is None:
        return []
    if not isinstance(old_value, list) or not isinstance(new_value, list):
        return []

    def index(items: list[Any]) -> dict[str, Any] | None:
        out: dict[str, Any] = {}
        for item in items:
            pair = _item_key_and_value(item, key_fields)
            if pair is None:
                return None
            if pair[0] in out:
                return None
            out[pair[0]] = pair[1]
        return out

    old_by_key = index(old_value)
    new_by_key = index(new_value)
    if old_by_key is None or new_by_key is None:
        return []

    ignored = _MEMBER_ATTRS_NOT_A_CHANGE.get(field, ())

    def comparable(member: Any) -> Any:
        if not isinstance(member, dict):
            return member
        return {k: v for k, v in member.items() if k not in ignored}

    changes: list[PlanValueChange] = []
    for key in sorted(set(old_by_key) | set(new_by_key)):
        before = old_by_key.get(key)
        after = new_by_key.get(key)
        if key not in new_by_key:
            changes.append(PlanValueChange(key=key, kind="removed", before=before))
        elif key not in old_by_key:
            changes.append(PlanValueChange(key=key, kind="added", after=after))
        elif comparable(before) != comparable(after):
            changes.append(PlanValueChange(key=key, kind="changed", before=before, after=after))
    return changes


def _format_change(change: PlanFieldChange) -> str:
    """One-line summary of a field change for the collapsed diff row.

    Collections are summarised by member counts — dumping both lists into the
    row is exactly the noise the per-member breakdown exists to remove.
    """
    if change.items:
        counts = {"added": 0, "changed": 0, "removed": 0}
        for item in change.items:
            counts[item.kind] += 1
        parts = [f"{n} {kind}" for kind, n in counts.items() if n]
        return f"{change.field}: {', '.join(parts)}"
    return f"{change.field}: {change.before!r} → {change.after!r}"


# Snapshot keys added to v2 without a version bump, with the value an older v2
# payload is read as carrying. Do not bump the version for an optional key: every
# open branch would become unmergeable, because
# ``plan_branch_sides.require_complete_base`` refuses a base of another version.
_V2_EVENT_DEFAULTS: dict[str, Any] = {
    "title": "",
    "superseded_by": None,
    "required_presence_threshold": None,
}
# Same for ``allow_multiple``: current-version diffs treat absent keys as real
# changes rather than version skew, so older v2 payloads are backfilled on read.
_V2_META_FIELD_DEFAULTS: dict[str, Any] = {"allow_multiple": False}
# Backfill ``json_schema`` and override ``required`` on older v2 snapshots so
# untouched variables do not diff or conflict as changed.
_V2_VARIABLE_DEFAULTS: dict[str, Any] = {"json_schema": None}
_V2_OVERRIDE_DEFAULTS: dict[str, Any] = {"required": False}


def _with_override_defaults(variable: Any) -> Any:
    overrides = variable.get("event_value_overrides") if isinstance(variable, dict) else None
    if not isinstance(overrides, list) or all(
        isinstance(o, dict) and _V2_OVERRIDE_DEFAULTS.keys() <= o.keys() for o in overrides
    ):
        return variable
    return {
        **variable,
        "event_value_overrides": [
            {**_V2_OVERRIDE_DEFAULTS, **o} if isinstance(o, dict) else o for o in overrides
        ],
    }


# Member attributes ignored when deciding if a collection changed. ``is_authored``
# can flip without changing the field's text value; it still appears in
# ``before``/``after``.
_MEMBER_ATTRS_NOT_A_CHANGE: dict[str, tuple[str, ...]] = {"field_values": ("is_authored",)}


def _with_ordered_meta_values(event: Any) -> Any:
    """Return ``event`` with ``meta_values`` sorted by ``_meta_value_order`` (same dict if sorted).

    Normalizes older stored revisions whose multi-value meta rows were saved in
    arbitrary DB order so unchanged events compare equal.
    """
    if not isinstance(event, dict):
        return event
    values = event.get("meta_values")
    if not isinstance(values, list) or not all(isinstance(value, dict) for value in values):
        return event
    ordered = sorted(values, key=_meta_value_order)
    if ordered == values:
        return event
    return {**event, "meta_values": ordered}


def with_snapshot_defaults(payload: dict[str, Any]) -> dict[str, Any]:
    """Backfill optional v2 snapshot keys and sort ``meta_values`` without mutating ``payload``.

    Upgrades older v2 snapshots on read so diffs, conflict scans and merges all
    compare the same shape without requiring a snapshot version bump. Returns
    the input object unchanged when nothing needs normalization.
    """
    filled = payload
    for key, defaults in (
        ("events", _V2_EVENT_DEFAULTS),
        ("meta_fields", _V2_META_FIELD_DEFAULTS),
        ("variables", _V2_VARIABLE_DEFAULTS),
    ):
        items = filled.get(key)
        if not isinstance(items, list):
            continue
        if all(isinstance(item, dict) and defaults.keys() <= item.keys() for item in items):
            continue
        filled = {
            **filled,
            key: [{**defaults, **item} if isinstance(item, dict) else item for item in items],
        }
    variables = filled.get("variables")
    if isinstance(variables, list):
        upgraded = [_with_override_defaults(variable) for variable in variables]
        if any(new is not old for new, old in zip(upgraded, variables, strict=True)):
            filled = {**filled, "variables": upgraded}
    events = filled.get("events")
    if isinstance(events, list):
        ordered_events = [_with_ordered_meta_values(event) for event in events]
        if any(new is not old for new, old in zip(ordered_events, events, strict=True)):
            filled = {**filled, "events": ordered_events}
    return filled


def _comparable(field: str, value: Any) -> Any:
    """``value`` with the attributes that are not a change on their own removed."""
    ignored = _MEMBER_ATTRS_NOT_A_CHANGE.get(field)
    if ignored is None or not isinstance(value, list):
        return value
    return [
        {k: v for k, v in member.items() if k not in ignored}
        if isinstance(member, dict)
        else member
        for member in value
    ]


def _snapshot_values_equal(old_value: Any, new_value: Any) -> bool:
    """Compare two snapshot values, treating empty dict and empty list as equal.

    Tolerates v1-to-v2 shape drift (for example v1 dict vs v2 list on empty
    ``event_value_overrides``); non-empty mismatched shapes compare unequal.
    """
    if (
        isinstance(old_value, (dict, list))
        and isinstance(new_value, (dict, list))
        and not old_value
        and not new_value
    ):
        return True
    return bool(old_value == new_value)


def _field_changes_between(
    old: dict[str, Any],
    new: dict[str, Any],
    keys: Iterable[str],
    *,
    old_is_current_version: bool,
) -> list[PlanFieldChange]:
    # Skip keys absent from ``old`` only when ``old`` predates
    # ``PLAN_SNAPSHOT_VERSION`` (v1 skew). On current-version payloads,
    # ``build_plan_snapshot`` emits every key, so an absent key is a real diff.
    changed_keys = [
        key
        for key in keys
        if (old_is_current_version or key in old)
        and not _snapshot_values_equal(
            _comparable(key, old.get(key)), _comparable(key, new.get(key))
        )
    ]
    field_changes: list[PlanFieldChange] = []
    for key in changed_keys:
        before = _sanitize_public_value(old.get(key))
        after = _sanitize_public_value(new.get(key))
        field_changes.append(
            PlanFieldChange(
                field=key,
                before=before,
                after=after,
                items=_collection_item_changes(key, before, after),
            )
        )
    return field_changes


def _public_state(item: dict[str, Any]) -> dict[str, Any]:
    """Return user-facing entity state for diff display, stripping internal keys.

    Drops ``id``, ``*_id``, ``order``, ``_*`` keys and nested
    ``field_definitions`` (which appear as separate diff entries).
    """
    return {
        key: _sanitize_public_value(value, key=key)
        for key, value in item.items()
        if key not in ("id", "order", "field_definitions")
        and not key.startswith("_")
        and not key.endswith("_id")
    }


def _entity_id(item: dict[str, Any]) -> str | None:
    """The entity's id, kept out of ``_public_state`` but needed to link to it."""
    value = item.get("id")
    return None if value is None else str(value)


# Entity types whose natural key nothing makes unique: an event's type and name,
# and the two fields a relation links. Event types, fields, variables and meta
# fields carry a unique constraint on theirs.
_SHARED_KEY_TYPES = ("event", "relation")


def _shared_key_warning(entity_type: str, name: str, parent: str | None) -> str:
    """Build a warning for an entry whose natural key is shared by multiple unplaced rows.

    Only emitted when id pairing leaves ambiguous namesakes that fall back to
    name matching. Does not claim the merge refuses: merging a branch is how
    analysts clean up duplicate namesakes.
    """
    if entity_type == "event":
        return (
            f"More than one event is named '{name}' in '{parent}'. This diff, the "
            "merge and a revert all match rows by name, so a change to one of them "
            "can show on, or land on, the other. Rename one of them before changing "
            "either."
        )
    return (
        f"More than one relation links the same two fields ({name}). This diff and a "
        "revert match relations by those fields, so a change to one of them can show "
        "on, or land on, the other. Remove one of them before changing either."
    )


# Said on the stand-in entry for a shared key whose two sides do not hold the
# same rows. The entry carries no field changes of its own because there is no
# honest way to name them: one row per key is matched, and the row the change
# was made to may not be the row that was matched.
_UNATTRIBUTABLE_CHANGE_WARNING = (
    "The two sides do not hold the same rows under this key. Rows are matched one per "
    "key, so this diff cannot say which of them was added, removed or edited — read "
    "both sides in full."
)


def _diff_set(
    *,
    entity_type: str,
    old_items: list[dict[str, Any]],
    new_items: list[dict[str, Any]],
    key_of: Callable[[dict[str, Any]], object],
    name_of: Callable[[dict[str, Any]], str],
    parent_of: Callable[[dict[str, Any]], str] | None = None,
    change_keys: Iterable[str],
    old_is_current_version: bool,
    collision_items: Sequence[dict[str, Any]] = (),
    pair_by_origin: bool = False,
    origins_complete: bool = False,
) -> list[PlanDiffEntry]:
    placed: list[PlanDiffEntry] = []
    if pair_by_origin:
        # Rows the ids place are entered here, one entry per row, and only the
        # keys the ids leave ambiguous go on to the one-row-per-key matching
        # below, warnings and all.
        placed, old_items, new_items = _placed_entries(
            entity_type=entity_type,
            old_items=old_items,
            new_items=new_items,
            key_of=key_of,
            name_of=name_of,
            parent_of=parent_of,
            change_keys=change_keys,
            old_is_current_version=old_is_current_version,
            origins_complete=origins_complete,
        )
    return [
        *placed,
        *_diff_by_key(
            entity_type=entity_type,
            old_items=old_items,
            new_items=new_items,
            key_of=key_of,
            name_of=name_of,
            parent_of=parent_of,
            change_keys=change_keys,
            old_is_current_version=old_is_current_version,
            collision_items=collision_items,
        ),
    ]


def _placed_entries(
    *,
    entity_type: str,
    old_items: list[dict[str, Any]],
    new_items: list[dict[str, Any]],
    key_of: Callable[[dict[str, Any]], object],
    name_of: Callable[[dict[str, Any]], str],
    parent_of: Callable[[dict[str, Any]], str] | None,
    change_keys: Iterable[str],
    old_is_current_version: bool,
    origins_complete: bool,
) -> tuple[list[PlanDiffEntry], list[dict[str, Any]], list[dict[str, Any]]]:
    """Emit diff entries for rows placed by ``pair_rows`` and return remaining ambiguous rows.

    Pairs by origin id or unique natural key, splitting renames into removed
    plus added entries. Ambiguous keys (such as namesakes on branches without
    complete origin ids) return for ``_diff_by_key`` to handle.
    """
    change_keys = tuple(change_keys)
    pairing = pair_rows(
        old_items,
        new_items,
        key_of_old=key_of,
        key_of_new=key_of,
        id_of_old=snapshot_id,
        ref_of_new=snapshot_ref,
        unplaced_are_new=origins_complete,
    )
    new_position = {id(item): index for index, item in enumerate(new_items)}
    old_position = {id(item): index for index, item in enumerate(old_items)}
    added = sorted(
        [*pairing.added, *(new for _, new in pairing.renamed)],
        key=lambda item: new_position[id(item)],
    )
    removed = sorted(
        [*pairing.removed, *(old for old, _ in pairing.renamed)],
        key=lambda item: old_position[id(item)],
    )
    entries = [
        PlanDiffEntry(
            entity_type=entity_type,
            kind="added",
            name=name_of(item),
            parent=parent_of(item) if parent_of else None,
            entity_id=_entity_id(item),
            after=_public_state(item),
        )
        for item in added
    ]
    entries.extend(
        PlanDiffEntry(
            entity_type=entity_type,
            kind="removed",
            name=name_of(item),
            parent=parent_of(item) if parent_of else None,
            entity_id=_entity_id(item),
            before=_public_state(item),
        )
        for item in removed
    )
    for old_item, new_item in sorted(pairing.pairs, key=lambda pair: new_position[id(pair[1])]):
        field_changes = _field_changes_between(
            old_item, new_item, change_keys, old_is_current_version=old_is_current_version
        )
        if not field_changes:
            continue
        entries.append(
            PlanDiffEntry(
                entity_type=entity_type,
                kind="changed",
                name=name_of(new_item),
                parent=parent_of(new_item) if parent_of else None,
                entity_id=_entity_id(new_item),
                changes=[_format_change(fc) for fc in field_changes],
                field_changes=field_changes,
                before=_public_state(old_item),
                after=_public_state(new_item),
            )
        )
    left_old = [item for olds, _ in pairing.ambiguous.values() for item in olds]
    left_new = [item for _, news in pairing.ambiguous.values() for item in news]
    return entries, left_old, left_new


def _diff_by_key(  # noqa: C901
    *,
    entity_type: str,
    old_items: list[dict[str, Any]],
    new_items: list[dict[str, Any]],
    key_of: Callable[[dict[str, Any]], object],
    name_of: Callable[[dict[str, Any]], str],
    parent_of: Callable[[dict[str, Any]], str] | None,
    change_keys: Iterable[str],
    old_is_current_version: bool,
    collision_items: Sequence[dict[str, Any]],
) -> list[PlanDiffEntry]:
    change_keys = tuple(change_keys)
    old_by_key = {key_of(item): item for item in old_items}
    new_by_key = {key_of(item): item for item in new_items}
    entries: list[PlanDiffEntry] = []

    # Events and relations reach this function only under a key that one diffed
    # side holds more than once, so ``collision_items`` (current main) adds no
    # warning of its own. A key that only main holds twice needs none: the merge
    # pairs main's rows with the base by id.
    shared_keys: set[object] = set()
    if entity_type in _SHARED_KEY_TYPES:
        for items in (old_items, new_items, collision_items):
            held = Counter(key_of(item) for item in items)
            shared_keys.update(key for key, count in held.items() if count > 1)

    def warnings_for(key: object, item: dict[str, Any]) -> list[str]:
        if key not in shared_keys:
            return []
        parent = parent_of(item) if parent_of else None
        return [_shared_key_warning(entity_type, name_of(item), parent)]

    def sides_hold_the_same_rows(key: object) -> bool:
        """Return True if old and new hold the same multiset of rows under ``key``.

        Compares unordered rows via ``_field_changes_between`` so unchanged
        namesake sets do not emit spurious diffs or hide real differences.
        """
        old_rows = [item for item in old_items if key_of(item) == key]
        new_rows = [item for item in new_items if key_of(item) == key]
        if len(old_rows) != len(new_rows):
            return False
        unpaired = list(new_rows)
        for old_row in old_rows:
            for index, candidate in enumerate(unpaired):
                if not _field_changes_between(
                    old_row,
                    candidate,
                    change_keys,
                    old_is_current_version=old_is_current_version,
                ):
                    del unpaired[index]
                    break
            else:
                return False
        return True

    # Keys an entry was raised for, so the stand-in pass below adds one only
    # where the collapse left the reviewer with nothing at all.
    entered: set[object] = set()

    for key, item in new_by_key.items():
        if key not in old_by_key:
            entered.add(key)
            entries.append(
                PlanDiffEntry(
                    entity_type=entity_type,
                    kind="added",
                    name=name_of(item),
                    parent=parent_of(item) if parent_of else None,
                    entity_id=_entity_id(item),
                    after=_public_state(item),
                    warnings=warnings_for(key, item),
                )
            )
    for key, item in old_by_key.items():
        if key not in new_by_key:
            entered.add(key)
            entries.append(
                PlanDiffEntry(
                    entity_type=entity_type,
                    kind="removed",
                    name=name_of(item),
                    parent=parent_of(item) if parent_of else None,
                    # The entity is gone from the new side, so the only id that
                    # resolves is the old one.
                    entity_id=_entity_id(item),
                    before=_public_state(item),
                    warnings=warnings_for(key, item),
                )
            )
    for key, new_item in new_by_key.items():
        old_item = old_by_key.get(key)
        if old_item is None:
            continue
        # Branch copies have independent UUIDs, so ``old_by_key`` and
        # ``new_by_key`` can pick different namesake representatives; skip when
        # both sides hold the same unordered set of rows.
        if key in shared_keys and sides_hold_the_same_rows(key):
            continue
        field_changes = _field_changes_between(
            old_item,
            new_item,
            change_keys,
            old_is_current_version=old_is_current_version,
        )
        if field_changes:
            entered.add(key)
            entries.append(
                PlanDiffEntry(
                    entity_type=entity_type,
                    kind="changed",
                    name=name_of(new_item),
                    parent=parent_of(new_item) if parent_of else None,
                    entity_id=_entity_id(new_item),
                    changes=[_format_change(fc) for fc in field_changes],
                    field_changes=field_changes,
                    before=_public_state(old_item),
                    after=_public_state(new_item),
                    warnings=warnings_for(key, new_item),
                )
            )

    # Emit a stand-in entry when a shared key differs across sides but the
    # collapsed last-row representatives happened to compare equal (for example
    # deleting a non-last namesake), so the change and warning stay visible.
    for key, new_item in new_by_key.items():
        old_item = old_by_key.get(key)
        if old_item is None or key in entered or key not in shared_keys:
            continue
        if sides_hold_the_same_rows(key):
            continue
        entries.append(
            PlanDiffEntry(
                entity_type=entity_type,
                kind="changed",
                name=name_of(new_item),
                parent=parent_of(new_item) if parent_of else None,
                entity_id=_entity_id(new_item),
                before=_public_state(old_item),
                after=_public_state(new_item),
                warnings=[
                    *warnings_for(key, new_item),
                    _UNATTRIBUTABLE_CHANGE_WARNING,
                ],
            )
        )
    return entries


def compute_plan_diff_entries(
    old_payload: dict[str, Any],
    new_payload: dict[str, Any],
    *,
    key_collisions_from: dict[str, Any] | None = None,
    origins_complete: bool = False,
) -> list[PlanDiffEntry]:
    """Compute flat diff entries between ``old_payload`` and ``new_payload``.

    ``key_collisions_from`` (current main) is read only to count shared keys. A key that
    only it holds twice gets no warning.
    Pass ``origins_complete=True`` only when the new side is main or a branch with
    ``origin_ids_complete``: namesakes the ids do not place are then entered as
    removed and added, without the shared-key warning.
    """
    old_payload = with_snapshot_defaults(old_payload)
    new_payload = with_snapshot_defaults(new_payload)
    collisions = with_snapshot_defaults(key_collisions_from) if key_collisions_from else {}
    entries: list[PlanDiffEntry] = []

    # Only the OLD payload's version governs skip-absent-key tolerance: a v1
    # (pre-bump) base legitimately lacks keys the v2 serializer added, but a
    # current-version base is expected to carry every change key, so a missing
    # key there is a genuine diff — not skew — and must not be dropped.
    # Absent/unknown snapshot_version is treated as older (tolerant).
    old_is_current_version = old_payload.get("snapshot_version") == PLAN_SNAPSHOT_VERSION

    entries.extend(
        _diff_set(
            entity_type="event_type",
            old_items=old_payload.get("event_types", []),
            new_items=new_payload.get("event_types", []),
            key_of=lambda item: item["name"],
            name_of=lambda item: item["name"],
            change_keys=DIFF_KEYS["event_type"],
            old_is_current_version=old_is_current_version,
        )
    )

    # Field definitions: key on (event_type_name, field_name) so a field
    # moved between types is recorded as a removal + an addition.
    old_fields: list[dict[str, Any]] = []
    for et in old_payload.get("event_types", []):
        for fd in et.get("field_definitions", []):
            old_fields.append({**fd, "_event_type_name": et["name"]})
    new_fields: list[dict[str, Any]] = []
    for et in new_payload.get("event_types", []):
        for fd in et.get("field_definitions", []):
            new_fields.append({**fd, "_event_type_name": et["name"]})
    entries.extend(
        _diff_set(
            entity_type="field_definition",
            old_items=old_fields,
            new_items=new_fields,
            key_of=lambda item: (item["_event_type_name"], item["name"]),
            name_of=lambda item: item["name"],
            parent_of=lambda item: item["_event_type_name"],
            change_keys=DIFF_KEYS["field_definition"],
            old_is_current_version=old_is_current_version,
        )
    )

    entries.extend(
        _diff_set(
            entity_type="event",
            old_items=old_payload.get("events", []),
            new_items=new_payload.get("events", []),
            key_of=lambda item: (item["event_type_name"], item["name"]),
            name_of=lambda item: item["name"],
            parent_of=lambda item: item["event_type_name"],
            change_keys=DIFF_KEYS["event"],
            old_is_current_version=old_is_current_version,
            collision_items=collisions.get("events", []),
            pair_by_origin=True,
            origins_complete=origins_complete,
        )
    )

    variable_entries = _diff_set(
        entity_type="variable",
        old_items=old_payload.get("variables", []),
        new_items=new_payload.get("variables", []),
        key_of=lambda item: item["name"],
        name_of=lambda item: item["name"],
        change_keys=DIFF_KEYS["variable"],
        old_is_current_version=old_is_current_version,
    )
    # Read here, where the new side is at hand: whether an event there still
    # names a variable that side no longer has decides whether its removal can
    # be housekeeping at all.
    note_references(variable_entries, new_payload)
    entries.extend(variable_entries)

    entries.extend(
        _diff_set(
            entity_type="meta_field",
            old_items=old_payload.get("meta_fields", []),
            new_items=new_payload.get("meta_fields", []),
            key_of=lambda item: item["name"],
            name_of=lambda item: item["name"],
            change_keys=DIFF_KEYS["meta_field"],
            old_is_current_version=old_is_current_version,
        )
    )

    entries.extend(
        _diff_set(
            entity_type="relation",
            old_items=old_payload.get("relations", []),
            new_items=new_payload.get("relations", []),
            key_of=lambda item: (
                item["source_event_type_name"],
                item["source_field_name"],
                item["target_event_type_name"],
                item["target_field_name"],
            ),
            name_of=lambda item: (
                f"{item['source_event_type_name']}.{item['source_field_name']}"
                f" → {item['target_event_type_name']}.{item['target_field_name']}"
            ),
            change_keys=DIFF_KEYS["relation"],
            old_is_current_version=old_is_current_version,
            collision_items=collisions.get("relations", []),
            pair_by_origin=True,
            origins_complete=origins_complete,
        )
    )

    return entries


def _summary_counts(entries: list[PlanDiffEntry]) -> dict[str, int]:
    out = {"added": 0, "removed": 0, "changed": 0}
    for entry in entries:
        out[entry.kind] += 1
    return out


async def create_revision(
    session: AsyncSession,
    slug: str,
    data: PlanRevisionCreate,
    *,
    user_id: uuid.UUID | None = None,
) -> PlanRevisionDetail:
    project = await resolve_project(session, slug)
    # The request's transaction has already read at READ COMMITTED, so the
    # snapshot needs a session of its own. The commit hands the connection back
    # first, so one request never holds two. The revision is written on the
    # request's session, where a concurrent project rename cannot abort it.
    await session.commit()
    async with AsyncSession(session.bind, expire_on_commit=False) as reader:
        await _begin_consistent_read(reader)
        payload = await build_plan_snapshot(reader, project.id)
    revision = PlanRevision(
        project_id=project.id,
        created_by=user_id,
        summary=data.summary,
        payload=payload,
    )
    session.add(revision)
    await session.commit()
    await session.refresh(revision)
    return PlanRevisionDetail(
        id=revision.id,
        project_id=revision.project_id,
        summary=revision.summary,
        created_at=revision.created_at,
        created_by=revision.created_by,
        kind=revision.kind,
        branch_id=revision.branch_id,
        entity_counts=_entity_counts(payload),
        payload=_public_snapshot_payload(payload),
    )


async def list_revisions(
    session: AsyncSession,
    slug: str,
    offset: int = 0,
    limit: int = PLAN_REVISIONS_DEFAULT_LIMIT,
) -> PlanRevisionList:
    project = await resolve_project(session, slug)
    total = (
        await session.execute(
            select(func.count(PlanRevision.id)).where(PlanRevision.project_id == project.id)
        )
    ).scalar_one()
    # Named columns, not whole ``PlanRevision`` rows: the list view shows counts
    # and nothing else from the payload, and selecting the entity would bring
    # every snapshot on the page along with it.
    rows = (
        await session.execute(
            select(
                PlanRevision.id,
                PlanRevision.project_id,
                PlanRevision.summary,
                PlanRevision.created_at,
                PlanRevision.created_by,
                PlanRevision.kind,
                PlanRevision.branch_id,
                *_entity_count_columns(session.get_bind().dialect.name),
            )
            .where(PlanRevision.project_id == project.id)
            .order_by(PlanRevision.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
    ).all()
    return PlanRevisionList(items=[_summary_from_counted_row(row) for row in rows], total=total)


async def _get_revision(
    session: AsyncSession, project_id: uuid.UUID, revision_id: uuid.UUID
) -> PlanRevision:
    revision = await session.get(PlanRevision, revision_id)
    if revision is None or revision.project_id != project_id:
        raise HTTPException(status_code=404, detail="Revision not found")
    return revision


async def load_revision(
    session: AsyncSession, project_id: uuid.UUID, revision_id: uuid.UUID
) -> PlanRevision:
    """The project's revision row, payload included; 404 for another project's or none."""
    return await _get_revision(session, project_id, revision_id)


async def get_revision(
    session: AsyncSession, slug: str, revision_id: uuid.UUID
) -> PlanRevisionDetail:
    project = await resolve_project(session, slug)
    revision = await _get_revision(session, project.id, revision_id)
    return PlanRevisionDetail(
        id=revision.id,
        project_id=revision.project_id,
        summary=revision.summary,
        created_at=revision.created_at,
        created_by=revision.created_by,
        kind=revision.kind,
        branch_id=revision.branch_id,
        entity_counts=_entity_counts(revision.payload or {}),
        payload=_public_snapshot_payload(revision.payload or {}),
    )


async def diff_revisions(
    session: AsyncSession,
    slug: str,
    revision_id: uuid.UUID,
    compare_to: uuid.UUID,
) -> PlanDiff:
    project = await resolve_project(session, slug)
    new_rev = await _get_revision(session, project.id, revision_id)
    old_rev = await _get_revision(session, project.id, compare_to)
    # Both are snapshots of main, whose rows are their own origin.
    entries = compute_plan_diff_entries(
        old_rev.payload or {}, new_rev.payload or {}, origins_complete=True
    )
    return PlanDiff(
        revision_id=new_rev.id,
        compare_to=old_rev.id,
        entries=entries,
        summary=_summary_counts(entries),
    )


def changelog_for_entries(
    entries: list[PlanDiffEntry], *, revision_id: uuid.UUID, compare_to: uuid.UUID
) -> PlanChangelog:
    items, summary, housekeeping_count = build_changelog(entries)
    return PlanChangelog(
        revision_id=revision_id,
        compare_to=compare_to,
        summary=summary,
        housekeeping_count=housekeeping_count,
        items=items,
        markdown=render_markdown(items, summary, housekeeping_count=housekeeping_count),
    )


async def changelog_revisions(
    session: AsyncSession,
    slug: str,
    revision_id: uuid.UUID,
    compare_to: uuid.UUID,
) -> PlanChangelog:
    """The diff between two revisions of main, as a readable changelog."""
    diff = await diff_revisions(session, slug, revision_id, compare_to)
    return changelog_for_entries(
        diff.entries, revision_id=diff.revision_id, compare_to=diff.compare_to
    )
