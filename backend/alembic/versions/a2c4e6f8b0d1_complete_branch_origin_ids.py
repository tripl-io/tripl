"""Backfill missing branch origin ids and drop ``plan_branches.origin_ids_complete``.

A merge pairs a branch with its base by ``origin_id`` and reads a base row no
branch row is paired with as deleted on the branch. So on every working branch
with ``origin_ids_complete = false``, merged and closed ones included, each
event and relation without an ``origin_id`` is linked to a row of the branch's
BASE revision, by the names that revision holds. Main may have renamed or
deleted the row since; the link is valid all the same (``Event.origin_id`` is
not a foreign key). Without a usable base revision the rows main has now are
read instead, those as old as the branch.

A row is linked only when no other row of the branch names the base row, in
this order:

1. Events of one type with the same ``source_name``, which is unique there.
2. Rows with the same natural key. When several rows share it (namesakes), as
   many pairs are made as both sides allow: rows copied when the branch opened
   before rows added later, and equal content before equal field values, equal
   position and, last, a stable order. PostgreSQL gives the copies the branch's
   own ``created_at``, so a later row is a newer one.

Every other row stays ``NULL`` ("new on this branch"). After that no key has
unlinked rows on both sides, so an untouched copy never reads as a deletion.
Two namesakes nothing tells apart can be linked the wrong way round, which
swaps their edits.

A branch that holds fewer namesakes than its base deleted or renamed one, and
the merge deletes the base rows left over. Which of them is a guess, so for a
branch not merged yet each namesake key whose merge result the links change is logged as
a warning, and the branch's approvals stop counting: ``plan_hash`` is cleared
and ``approved`` goes back to ``ready_for_review``.

Downgrade re-adds the column as ``true`` for all rows and keeps the links. That
is safe because no key has unlinked rows on both sides. Approvals stay cleared.

Revision ID: a2c4e6f8b0d1
Revises: f1c3e5a7b9d2
Create Date: 2026-12-29 21:00:00.000000

"""

from __future__ import annotations

import json
import logging
import uuid
from collections import defaultdict, deque
from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping, Sequence
from datetime import datetime
from typing import Any, NamedTuple

import sqlalchemy as sa
from alembic import op

revision: str = "a2c4e6f8b0d1"
down_revision: str | None = "f1c3e5a7b9d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Alembic's own logger, which alembic.ini sends to the console.
logger = logging.getLogger("alembic.runtime.migration")

_UUID = sa.Uuid()
_TIME = sa.DateTime(timezone=True)

_plan_branches = sa.table(
    "plan_branches",
    sa.column("id", _UUID),
    sa.column("project_id", _UUID),
    sa.column("kind"),
    sa.column("status"),
    sa.column("base_revision_id", _UUID),
    sa.column("created_at", _TIME),
    sa.column("origin_ids_complete", sa.Boolean()),
)
_plan_revisions = sa.table(
    "plan_revisions", sa.column("id", _UUID), sa.column("payload", sa.JSON())
)
_approvals = sa.table(
    "plan_branch_approvals", sa.column("branch_id", _UUID), sa.column("plan_hash", sa.String())
)
_event_types = sa.table(
    "event_types",
    sa.column("id", _UUID),
    sa.column("name", sa.String()),
    sa.column("created_at", _TIME),
)
_field_definitions = sa.table(
    "field_definitions", sa.column("id", _UUID), sa.column("name", sa.String())
)
_meta_fields = sa.table(
    "meta_field_definitions", sa.column("id", _UUID), sa.column("name", sa.String())
)
_events = sa.table(
    "events",
    sa.column("id", _UUID),
    sa.column("branch_id", _UUID),
    sa.column("event_type_id", _UUID),
    sa.column("name", sa.String()),
    sa.column("origin_id", _UUID),
    sa.column("created_at", _TIME),
    sa.column("source_name", sa.String()),
    sa.column("title", sa.String()),
    sa.column("description", sa.String()),
    sa.column("status"),
    sa.column("order", sa.Integer()),
)
_field_values = sa.table(
    "event_field_values",
    sa.column("event_id", _UUID),
    sa.column("field_definition_id", _UUID),
    sa.column("value", sa.String()),
)
_meta_values = sa.table(
    "event_meta_values",
    sa.column("event_id", _UUID),
    sa.column("meta_field_definition_id", _UUID),
    sa.column("value", sa.String()),
)
_tags = sa.table("event_tags", sa.column("event_id", _UUID), sa.column("name", sa.String()))
_relations = sa.table(
    "event_type_relations",
    sa.column("id", _UUID),
    sa.column("branch_id", _UUID),
    sa.column("source_event_type_id", _UUID),
    sa.column("source_field_id", _UUID),
    sa.column("target_event_type_id", _UUID),
    sa.column("target_field_id", _UUID),
    sa.column("origin_id", _UUID),
    sa.column("relation_type", sa.String()),
    sa.column("description", sa.String()),
)

_RELATION_KEY = (
    "source_event_type_name",
    "source_field_name",
    "target_event_type_name",
    "target_field_name",
)


class _Row(NamedTuple):
    """An event or a relation, live or as a base revision recorded it."""

    id: uuid.UUID
    key: tuple[str, ...]
    content: str
    values: str = ""
    order: int = 0
    source_name: str | None = None
    origin_id: uuid.UUID | None = None
    created_at: datetime | None = None


def _same_source(row: _Row) -> Hashable:
    return (row.key[0], row.source_name) if row.source_name else None


# How two rows of one natural key are matched, the strongest evidence first.
_LIKENESS: tuple[Callable[[_Row], Hashable], ...] = (
    lambda row: (row.key, row.content),
    lambda row: (row.key, row.values, row.order),
    lambda row: (row.key, row.values),
    lambda row: (row.key, row.order),
    lambda row: row.key,
)


def _text(*parts: object) -> str:
    """The parts as comparable text; a key an old payload lacks equals an empty value."""
    return json.dumps([part or None for part in parts], sort_keys=True, default=str)


def _event_row(
    row_id: uuid.UUID,
    type_name: str,
    item: Mapping[str, Any],
    *,
    values: Iterable[tuple[object, object]],
    metas: Iterable[tuple[object, object]],
    tags: Iterable[object],
    origin_id: uuid.UUID | None = None,
    created_at: datetime | None = None,
) -> _Row:
    value_text = _text(sorted((str(name), str(value)) for name, value in values))
    return _Row(
        id=row_id,
        key=(type_name, item["name"]),
        content=_text(
            *(item.get(f) for f in ("source_name", "title", "description", "status", "order")),
            value_text,
            sorted((str(name), str(value)) for name, value in metas),
            sorted(str(tag) for tag in tags),
        ),
        values=value_text,
        order=item.get("order") or 0,
        source_name=item.get("source_name"),
        origin_id=origin_id,
        created_at=created_at,
    )


def _base_row(collection: str, item: object) -> _Row | None:
    """One entry of a base revision, or None when it lacks its id or a name."""
    if not isinstance(item, dict):
        return None
    names = ("event_type_name", "name") if collection == "events" else _RELATION_KEY
    if not all(isinstance(item.get(name), str) for name in names):
        return None
    try:
        row_id = uuid.UUID(str(item.get("id")))
    except ValueError:
        return None
    if collection == "relations":
        return _Row(
            id=row_id,
            key=tuple(item[name] for name in names),
            content=_text(item.get("relation_type"), item.get("description")),
        )

    def pairs(field: str, name: str) -> list[tuple[object, object]]:
        return [(v.get(name), v.get("value")) for v in item.get(field) or [] if isinstance(v, dict)]

    return _event_row(
        row_id,
        item["event_type_name"],
        item,
        values=pairs("field_values", "field_name"),
        metas=pairs("meta_values", "meta_field_name"),
        tags=item.get("tags") or [],
    )


def _base_rows(payload: object, collection: str) -> list[_Row] | None:
    """The base's rows, or None when it does not record every id and name."""
    items = payload.get(collection) if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return None
    rows = [row for item in items if (row := _base_row(collection, item)) is not None]
    return rows if len(rows) == len(items) else None


def _live_events(bind: sa.Connection, branch_id: uuid.UUID) -> list[_Row]:
    def by_event(
        value: sa.TableClause, *columns: sa.ColumnElement[Any], definition: Any = None
    ) -> dict[uuid.UUID, list[Any]]:
        source = value.join(_events, _events.c.id == value.c.event_id)
        if definition is not None:
            table, reference = definition
            source = source.join(table, table.c.id == reference)
        found: dict[uuid.UUID, list[Any]] = defaultdict(list)
        for event_id, *parts in bind.execute(
            sa.select(value.c.event_id, *columns)
            .select_from(source)
            .where(_events.c.branch_id == branch_id)
        ):
            found[event_id].append(tuple(parts) if len(parts) > 1 else parts[0])
        return found

    values = by_event(
        _field_values,
        _field_definitions.c.name,
        _field_values.c.value,
        definition=(_field_definitions, _field_values.c.field_definition_id),
    )
    metas = by_event(
        _meta_values,
        _meta_fields.c.name,
        _meta_values.c.value,
        definition=(_meta_fields, _meta_values.c.meta_field_definition_id),
    )
    tags = by_event(_tags, _tags.c.name)
    rows = bind.execute(
        sa.select(_events, _event_types.c.name.label("type_name"))
        .select_from(_events.join(_event_types, _event_types.c.id == _events.c.event_type_id))
        .where(_events.c.branch_id == branch_id)
    ).mappings()
    return [
        _event_row(
            row["id"],
            row["type_name"],
            row,
            values=values.get(row["id"], ()),
            metas=metas.get(row["id"], ()),
            tags=tags.get(row["id"], ()),
            origin_id=row["origin_id"],
            created_at=row["created_at"],
        )
        for row in rows
    ]


def _live_relations(bind: sa.Connection, branch_id: uuid.UUID) -> list[_Row]:
    """A relation records no time, so it counts as old as the newer of its two types."""
    source_type, target_type = _event_types.alias("source_type"), _event_types.alias("target_type")
    source_field = _field_definitions.alias("source_field")
    target_field = _field_definitions.alias("target_field")
    rows = bind.execute(
        sa.select(
            _relations.c.id,
            _relations.c.origin_id,
            _relations.c.relation_type,
            _relations.c.description,
            source_type.c.name,
            source_field.c.name,
            target_type.c.name,
            target_field.c.name,
            source_type.c.created_at,
            target_type.c.created_at,
        )
        .select_from(
            _relations.join(source_type, source_type.c.id == _relations.c.source_event_type_id)
            .join(source_field, source_field.c.id == _relations.c.source_field_id)
            .join(target_type, target_type.c.id == _relations.c.target_event_type_id)
            .join(target_field, target_field.c.id == _relations.c.target_field_id)
        )
        .where(_relations.c.branch_id == branch_id)
    )
    return [
        _Row(
            id=row_id,
            key=tuple(names),
            content=_text(relation_type, description),
            origin_id=origin_id,
            created_at=max(source_time, target_time),
        )
        for row_id, origin_id, relation_type, description, *names, source_time, target_time in rows
    ]


_LIVE = {"events": _live_events, "relations": _live_relations}
_TABLES = {"events": _events, "relations": _relations}


def _link(base: list[_Row], branch: list[_Row], opened_at: datetime) -> dict[uuid.UUID, _Row]:
    """The base row of each unplaced branch row that has one, by branch row id."""
    claimed = {row.origin_id for row in branch}
    free = {row.id: row for row in base if row.id not in claimed}
    unplaced = sorted(
        (row for row in branch if row.origin_id is None),
        key=lambda row: (row.created_at or opened_at, str(row.id)),
    )
    links: dict[uuid.UUID, _Row] = {}

    def match(rows: list[_Row], likeness: Callable[[_Row], Hashable]) -> None:
        waiting: dict[Hashable, deque[_Row]] = defaultdict(deque)
        for row in free.values():
            waiting[likeness(row)].append(row)
        waiting.pop(None, None)
        for row in rows:
            if row.id not in links and (found := waiting.get(likeness(row))):
                links[row.id] = found.popleft()
                del free[links[row.id].id]

    match(unplaced, _same_source)
    copies = [row for row in unplaced if (row.created_at or opened_at) <= opened_at]
    for rows in (copies, unplaced):
        for likeness in _LIKENESS:
            match(rows, likeness)
    return links


def _changed_namesakes(
    base: list[_Row], branch: list[_Row], links: Mapping[uuid.UUID, _Row]
) -> Iterator[tuple[tuple[str, ...], int, int, list[_Row]]]:
    """Each shared key whose merge result the links change.

    Yields the key, how many unplaced rows the branch and the base held under
    it, and the base rows left without a branch row.
    """
    claimed = {row.origin_id for row in branch}
    linked = {row.id for row in links.values()}
    olds: dict[tuple[str, ...], list[_Row]] = defaultdict(list)
    news: dict[tuple[str, ...], list[_Row]] = defaultdict(list)
    for row in base:
        if row.id not in claimed:
            olds[row.key].append(row)
    for row in branch:
        if row.origin_id is None:
            news[row.key].append(row)
    for key in sorted(olds.keys() & news.keys()):
        if len(olds[key]) == len(news[key]) == 1:
            continue
        left = [row for row in olds[key] if row.id not in linked]
        if left or any(
            row.id not in links or links[row.id].content != row.content for row in news[key]
        ):
            yield key, len(news[key]), len(olds[key]), left


def _complete_branch(bind: sa.Connection, branch: Any, main_id: uuid.UUID | None) -> None:
    payload = bind.scalar(
        sa.select(_plan_revisions.c.payload).where(_plan_revisions.c.id == branch.base_revision_id)
    )
    review_again = False
    for collection, table in _TABLES.items():
        rows = _LIVE[collection](bind, branch.id)
        base = _base_rows(payload, collection)
        links: dict[uuid.UUID, _Row] = {}
        if base is not None:
            links = _link(base, rows, branch.created_at)
        elif main_id is not None:
            on_main = _LIVE[collection](bind, main_id)
            old = [row for row in on_main if row.created_at and row.created_at <= branch.created_at]
            links = _link(sorted(old, key=lambda row: str(row.id)), rows, branch.created_at)
        if links:
            bind.execute(
                sa.update(table)
                .where(table.c.id == sa.bindparam("row_id"))
                .values(origin_id=sa.bindparam("base_id")),
                [{"row_id": row_id, "base_id": row.id} for row_id, row in links.items()],
            )
        if base is None or str(branch.status) == "merged":
            continue
        for key, held, in_base, left in _changed_namesakes(base, rows, links):
            review_again = True
            logger.warning(
                "Plan branch %s: %d of its %s and %d of its base's share the name %s and were "
                "linked by likeness. Check them in the branch's diff before merging. Main rows "
                "the merge would delete: %s",
                branch.id,
                held,
                collection,
                in_base,
                " / ".join(key),
                ", ".join(str(row.id) for row in left) or "none",
            )
    if not review_again:
        return
    bind.execute(
        sa.update(_approvals).where(_approvals.c.branch_id == branch.id).values(plan_hash=None)
    )
    if str(branch.status) == "approved":
        # A literal, so PostgreSQL reads it as the column's enum type.
        bind.execute(
            sa.update(_plan_branches)
            .where(_plan_branches.c.id == branch.id)
            .values(status=sa.literal_column("'ready_for_review'"))
        )


def upgrade() -> None:
    bind = op.get_bind()
    branches = bind.execute(sa.select(_plan_branches)).all()
    # ``kind`` and ``status`` are PostgreSQL enums, so they are compared here.
    main_ids = {row.project_id: row.id for row in branches if str(row.kind) == "main"}
    for branch in branches:
        if str(branch.kind) == "working" and not branch.origin_ids_complete:
            _complete_branch(bind, branch, main_ids.get(branch.project_id))
    op.drop_column("plan_branches", "origin_ids_complete")


def downgrade() -> None:
    op.add_column(
        "plan_branches",
        sa.Column(
            "origin_ids_complete", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
    )
    op.execute(sa.update(_plan_branches).values(origin_ids_complete=sa.true()))
