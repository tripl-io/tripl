"""A plan branch as it will be once it merges into main as main is NOW (tripl-cr5l.49).

A branch is a copy of main taken when it opened. Checked as it stands, it
lacks everything main gained since — events, fields, enum values — so code
that uses them reads as wrong on the branch while it is fine on main and will
be fine after the merge. ``merged_plan`` answers with the plan a check should
read instead: what the branch changed comes from the branch, everything else
from current main.

It reuses "Update from main" end to end: ``plan_three_way`` decides what main
brings and where both sides changed the same field, and
``plan_branch_three_way_apply.apply_ops`` plays those ops onto the branch's
snapshot (not its rows). Where both sides changed a field, the branch's value
is used unless a current choice is stored on the branch (the one the merge itself
and the update read), and every such overlap is reported so it is settled before
the branch merges.

One rule follows the merge rather than the update: an event's status. A
merge never archives main's event because the branch did, and keeps the
higher of two other statuses (``merged_status``), so the
merged plan's statuses are the ones main will hold after the merge.

Read-only: no lock is taken and nothing is written. On PostgreSQL the three
snapshots are read in one REPEATABLE READ transaction of their own, so the
base, main and the branch describe one moment (READ COMMITTED would let a
commit between the reads show as a change nobody made).
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.plan_branch import BranchKind, PlanBranch
from tripl.services.plan.plan_branch_conflicts import is_behind, load_current_choices
from tripl.services.plan.plan_branch_landing import merged_status
from tripl.services.plan.plan_branch_lookup import (
    _CONSISTENT_READ_ISOLATION,
    _begin_consistent_read,
    ensure_main_branch_id,
)
from tripl.services.plan.plan_branch_service import _DIFF_COUNTED_STATUSES
from tripl.services.plan.plan_branch_sides import base_is_complete, read_sides
from tripl.services.plan.plan_branch_three_way import plan_three_way
from tripl.services.plan.plan_branch_three_way_apply import apply_ops
from tripl.services.plan.plan_branch_three_way_model import PRESENCE_FIELD, ThreeWay
from tripl.services.plan.plan_revision_service import plan_snapshot_hash

# Why a branch is checked as it stands rather than merged with main.
UNAVAILABLE_MAIN = "main"
UNAVAILABLE_BRANCH_ENDED = "branch_ended"
UNAVAILABLE_NO_BASE = "no_base"
UNAVAILABLE_INCOMPLETE_BASE = "incomplete_base"
UNAVAILABLE_UPDATE_BLOCKED = "update_blocked"

_MESSAGES = {
    UNAVAILABLE_MAIN: "The plan checked is main; there is nothing to merge.",
    UNAVAILABLE_BRANCH_ENDED: (
        "The branch is merged or closed: it is checked as it was when it ended."
    ),
    UNAVAILABLE_NO_BASE: (
        "The branch has no recorded base, so what main changed since it opened is "
        "unknown. It is checked as it stands."
    ),
    UNAVAILABLE_INCOMPLETE_BASE: (
        "The branch was opened before complete merge baselines, so it cannot be "
        "combined with main. It is checked as it stands; copy its changes to a new "
        "branch to check it against current main."
    ),
}

# Per entity type, the fields whose value can change a check's verdict
# (``plan_validation_service`` reads only these); an overlap on any other field
# (a description, a colour, a photo) is reported but cannot move a verdict.
_CHECKED_FIELDS: dict[str, frozenset[str]] = {
    "event_type": frozenset({PRESENCE_FIELD}),
    "field_definition": frozenset(
        {
            PRESENCE_FIELD,
            "field_type",
            "is_required",
            "enum_options",
            "contract_regex",
            "contract_min_value",
            "contract_max_value",
        }
    ),
    "event": frozenset({PRESENCE_FIELD, "name", "source_name", "status", "field_values"}),
    "variable": frozenset(
        {
            PRESENCE_FIELD,
            "name",
            "source_name",
            "bindings",
            "allowed_values",
            "variable_type",
            "event_value_overrides",
        }
    ),
    "meta_field": frozenset(),
    "relation": frozenset(),
}


@dataclass(frozen=True)
class MergedPlan:
    """The merged plan, or why the branch is checked as it stands.

    ``payload`` is None when there is no merged plan: ``unavailable`` names why
    (``main``, ``branch_ended``, ``no_base``, ``incomplete_base``,
    ``update_blocked``) and ``message`` says it in words.
    """

    payload: dict[str, Any] | None
    behind: bool | None = None
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    unavailable: str | None = None
    message: str | None = None
    main_hash: str | None = None


def affects_check(entity_type: str, field_name: str) -> bool:
    return field_name in _CHECKED_FIELDS.get(entity_type, frozenset())


def _taken(row: Mapping[str, Any], choice: str | None) -> str:
    """The side whose value the merged plan holds for one overlap.

    The branch's unless main's is chosen on the branch, with one exception the
    merge itself makes: an event's status. ``merge_statuses`` keeps main's
    where the branch archived the event or set a status ranked below main's,
    so the note names main's then, as the merged plan holds it.
    """
    if choice == "ours":
        return "main"
    if row["entity_type"] == "event" and row["field"] == "status":
        main_status, branch_status = row.get("ours"), row.get("theirs")
        if main_status is not None and branch_status is not None:
            main_event = {"status": main_status}
            status, _dropped = merged_status(main_event, main_event, {"status": branch_status})
            if status != branch_status:
                return "main"
    return "branch"


def conflict_notes(
    plan: ThreeWay, stored: Mapping[tuple[str, str, str], str]
) -> list[dict[str, Any]]:
    """Every overlap of ``plan``, with the side whose value the merged plan holds."""
    notes: list[dict[str, Any]] = []
    for row in plan.rows:
        key = (row["entity_type"], row["name"], row["field"])
        choice = stored.get(key)
        if row["field"] == PRESENCE_FIELD:
            kind = "presence"
        elif row.get("added_on_both"):
            kind = "added_on_both"
        else:
            kind = "changed_on_both"
        notes.append(
            {
                "entity_type": row["entity_type"],
                "name": row["name"],
                "label": row["label"],
                "parent": row.get("parent"),
                "field": row["field"],
                "kind": kind,
                "taken": _taken(row, choice),
                "stored_choice": choice in ("ours", "theirs"),
                "affects_check": affects_check(row["entity_type"], row["field"]),
            }
        )
    for blocker in plan.blockers:
        if blocker.get("kind") != "identity_clash":
            continue
        notes.append(
            {
                "entity_type": blocker["entity_type"],
                "name": blocker["name"],
                "label": blocker["name"],
                "parent": None,
                "field": str(blocker.get("field") or "name"),
                "kind": "identity_clash",
                "taken": "both",
                "stored_choice": False,
                "affects_check": True,
            }
        )
    return notes


def merge_statuses(merged: dict[str, Any], main: Mapping[str, Any]) -> dict[str, Any]:
    """``merged`` with each paired event's status as the merge leaves it on main.

    The update keeps the branch's status where only the branch changed it; the
    merge then reads the updated branch against main (its new base) and never
    lands an archive, nor a status that ranks below main's.
    """
    main_events = {str(item["id"]): item for item in main.get("events", [])}
    events: list[dict[str, Any]] = []
    for event in merged.get("events", []):
        main_event = main_events.get(str(event.get("origin_id") or ""))
        if main_event is not None and event.get("status") != main_event.get("status"):
            status, _dropped = merged_status(main_event, main_event, event)
            event = {**event, "status": status}
        events.append(event)
    return {**merged, "events": events}


@asynccontextmanager
async def _consistent_reader(session: AsyncSession) -> AsyncIterator[AsyncSession]:
    """A session whose reads share one state: its own on PostgreSQL, else ``session``.

    The request's session has already begun its transaction (auth read the
    user through it), and PostgreSQL fixes the isolation level at the first
    statement, so the consistent read needs a session of its own — the one
    ``create_branch`` takes for the same reason, also after committing the
    request's, so one request never holds two pooled connections. A database
    without such a level (SQLite, the test suite) reads on the request's
    session.
    """
    if _CONSISTENT_READ_ISOLATION.get(session.get_bind().dialect.name) is None:
        yield session
        return
    # End the request's transaction first, as ``create_branch`` does, so its
    # connection goes back to the pool before the reader takes one: a request
    # holding one connection while it waits for a second would, with enough
    # checks running at once, leave the whole pool held by requests that all
    # wait. That transaction holds only reads (the auth dependency commits its
    # own write) plus, at most, a lazily created main branch; the request's
    # objects stay loaded (``expire_on_commit=False``) and its next statement
    # begins a new transaction once the reader has given its connection back.
    await session.commit()
    async with AsyncSession(session.bind, expire_on_commit=False) as reader:
        await _begin_consistent_read(reader)
        try:
            yield reader
        finally:
            await reader.rollback()


def _unavailable(
    reason: str, *, behind: bool | None = None, message: str | None = None
) -> MergedPlan:
    return MergedPlan(
        payload=None, behind=behind, unavailable=reason, message=message or _MESSAGES.get(reason)
    )


def _behind(three: ThreeWay, base: dict[str, Any], main: dict[str, Any]) -> bool:
    return three.main_moved() or is_behind(base, main)


async def merged_plan(
    session: AsyncSession, project_id: uuid.UUID, branch_id: uuid.UUID
) -> MergedPlan:
    """The plan of ``branch_id`` merged into current main, read-only."""
    branch = await session.get(PlanBranch, branch_id)
    if branch is None or branch.project_id != project_id:
        # ``resolve_branch_id`` answered 404 for this already.
        return _unavailable(UNAVAILABLE_MAIN)
    if branch.kind == BranchKind.main.value:
        return _unavailable(UNAVAILABLE_MAIN)
    if branch.status not in _DIFF_COUNTED_STATUSES:
        return _unavailable(UNAVAILABLE_BRANCH_ENDED)
    main_branch_id = await ensure_main_branch_id(session, project_id)

    async with _consistent_reader(session) as reader:
        # Read the branch row again inside the consistent read: an "Update from
        # main" or a close committed since the check above would otherwise pair
        # this row's old base and origin flags with newer branch rows.
        branch = await reader.get(PlanBranch, branch_id, populate_existing=True)
        if branch is None or branch.status not in _DIFF_COUNTED_STATUSES:
            return _unavailable(UNAVAILABLE_BRANCH_ENDED)
        origins_complete = bool(branch.origin_ids_complete)
        sides = await read_sides(reader, project_id, branch, main_branch_id)
        base = sides.base
        if base is None:
            return _unavailable(UNAVAILABLE_NO_BASE)
        if not base_is_complete(base):
            behind = await asyncio.to_thread(is_behind, base, sides.main)
            return _unavailable(UNAVAILABLE_INCOMPLETE_BASE, behind=behind)

        def plan(stored: Mapping[tuple[str, str, str], str]) -> ThreeWay:
            return plan_three_way(
                base,
                sides.main,
                sides.branch,
                origins_complete=origins_complete,
                resolutions=stored,
                default_choice="theirs",
            )

        three = await asyncio.to_thread(plan, {})
        stored = await load_current_choices(reader, branch.id, three.rows)
    if stored:
        three = await asyncio.to_thread(plan, stored)

    behind = await asyncio.to_thread(_behind, three, base, sides.main)
    ambiguous = [blocker for blocker in three.blockers if blocker.get("kind") != "identity_clash"]
    if ambiguous:
        # A change of main's the branch's pairing cannot place: there is no
        # telling which of the branch's namesakes it belongs to.
        return _unavailable(
            UNAVAILABLE_UPDATE_BLOCKED, behind=behind, message=str(ambiguous[0]["message"])
        )

    def build() -> tuple[dict[str, Any], str]:
        merged = apply_ops(sides.branch, sides.main, three.ops, origins_complete=origins_complete)
        return merge_statuses(merged, sides.main), plan_snapshot_hash(sides.main)

    payload, main_hash = await asyncio.to_thread(build)
    return MergedPlan(
        payload=payload,
        behind=behind,
        conflicts=conflict_notes(three, stored),
        main_hash=main_hash,
    )
