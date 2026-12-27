"""Single definition of which scan configs govern an event type or block deletions.

Shared by ``event_service`` for event name resolution and by the three field
removal paths (schema drift accept, plan UI delete, branch merge) plus both
event-type delete paths (CRUD delete, branch merge) so they never disagree on
which scans are affected or how 409 conflicts are worded.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import and_, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core.analyzers.event_plan import name_format_base_columns
from tripl.models.event_type import EventType
from tripl.models.plan_branch import BranchKind, PlanBranch
from tripl.models.scan_config import ScanConfig

__all__ = [
    "configs_naming_column",
    "event_type_binding_conflict_detail",
    "governing_config",
    "governing_name_format",
    "load_governing_scan_configs",
    "load_governing_scan_configs_by_type",
    "name_format_conflict_detail",
    "scan_configs_binding_event_types",
    "scan_configs_blocking_field_removal",
    "scan_configs_blocking_field_removals",
]


async def load_governing_scan_configs(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    event_type_id: uuid.UUID,
) -> list[ScanConfig]:
    """Scan configs with a non-blank name format that can name this event type.

    One event type at a time; :func:`load_governing_scan_configs_by_type` is the
    same predicate for many, and this is a thin call through it so the two
    cannot disagree.
    """
    by_type = await load_governing_scan_configs_by_type(
        session, project_id=project_id, event_type_ids=[event_type_id]
    )
    return by_type.get(event_type_id, [])


async def load_governing_scan_configs_by_type(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    event_type_ids: Sequence[uuid.UUID],
    require_name_format: bool = True,
) -> dict[uuid.UUID, list[ScanConfig]]:
    """Load governing scan configs per event type in three queries.

    Matches three arms:
    - Direct binding: ``ScanConfig.event_type_id == type_id``.
    - Main counterpart by name: ``ScanConfig`` binds main-branch type ids while
      working branches deep-copy ``EventType`` under new ids, so matching main's
      same-named type keeps branch authoring aligned with live scans.
    - Grouped scans: ``event_type_id IS NULL`` and ``event_type_column IS NOT NULL``.
      Check both: deleting a bound type sets ``event_type_id`` to NULL, and without an
      ``event_type_column`` that scan discovers no types and governs none.

    Excludes blank ``event_name_format`` when ``require_name_format=True``; pass
    ``False`` to find scans reading the type regardless of naming format.
    """
    wanted = list(dict.fromkeys(event_type_ids))
    if not wanted:
        return {}
    type_rows = (
        await session.execute(
            select(EventType.id, EventType.name, EventType.branch_id).where(
                EventType.project_id == project_id, EventType.id.in_(wanted)
            )
        )
    ).all()
    main_id_by_name: dict[str, uuid.UUID] = {}
    if type_rows:
        main_rows = (
            await session.execute(
                select(EventType.name, EventType.id)
                .join(PlanBranch, PlanBranch.id == EventType.branch_id)
                .where(
                    EventType.project_id == project_id,
                    PlanBranch.kind == BranchKind.main.value,
                    EventType.name.in_({name for _, name, _ in type_rows}),
                )
            )
        ).all()
        main_id_by_name = {name: type_id for name, type_id in main_rows}
    governing_ids: dict[uuid.UUID, set[uuid.UUID]] = {type_id: {type_id} for type_id in wanted}
    for type_id, name, _branch_id in type_rows:
        counterpart = main_id_by_name.get(name)
        if counterpart is not None:
            governing_ids[type_id].add(counterpart)
    every_bound_id = set().union(*governing_ids.values())
    rows = (
        (
            await session.execute(
                select(ScanConfig).where(
                    ScanConfig.project_id == project_id,
                    ScanConfig.event_name_format.is_not(None) if require_name_format else true(),
                    or_(
                        ScanConfig.event_type_id.in_(every_bound_id),
                        and_(
                            ScanConfig.event_type_id.is_(None),
                            ScanConfig.event_type_column.is_not(None),
                        ),
                    ),
                )
            )
        )
        .scalars()
        .all()
    )
    live = [row for row in rows if not require_name_format or (row.event_name_format or "").strip()]
    return {
        type_id: [
            row
            for row in live
            if row.event_type_id is None or row.event_type_id in governing_ids[type_id]
        ]
        for type_id in wanted
    }


def governing_name_format(configs: Sequence[ScanConfig]) -> str | None:
    """Select the winning ``event_name_format`` from governing ``configs``.

    Bound configs (``event_type_id is not None``, including main counterparts
    for branch copies) beat unbound grouped configs; ties break on latest
    ``updated_at``.
    """
    config = governing_config(configs)
    return config.event_name_format if config is not None else None


def governing_config(configs: Sequence[ScanConfig]) -> ScanConfig | None:
    """The config :func:`governing_name_format` reads its format from."""
    if not configs:
        return None
    bound = [row for row in configs if row.event_type_id is not None]
    pool = list(bound or configs)
    pool.sort(key=lambda row: row.updated_at, reverse=True)
    return pool[0]


def configs_naming_column(configs: Sequence[ScanConfig], column: str) -> list[ScanConfig]:
    """The subset of ``configs`` whose event name format needs ``column``."""
    return [
        config for config in configs if column in name_format_base_columns(config.event_name_format)
    ]


async def scan_configs_blocking_field_removal(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    event_type_id: uuid.UUID,
    field_name: str,
) -> list[ScanConfig]:
    """Configs that would lose their event name if ``field_name`` were deleted.

    The whole rule in one call, so the three delete doors cannot each assemble it
    slightly differently.
    """
    configs = await load_governing_scan_configs(
        session, project_id=project_id, event_type_id=event_type_id
    )
    return configs_naming_column(configs, field_name)


async def scan_configs_blocking_field_removals(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    removals: Sequence[tuple[uuid.UUID, str]],
) -> dict[tuple[uuid.UUID, str], list[ScanConfig]]:
    """Batch version of :func:`scan_configs_blocking_field_removal` in three queries.

    Used by branch merge to avoid one query per removed field inside an open
    transaction. Returns only blocked ``(event_type_id, field_name)`` keys; an
    empty dict means all removals are clear.
    """
    by_event_type: dict[uuid.UUID, list[str]] = {}
    for event_type_id, field_name in removals:
        by_event_type.setdefault(event_type_id, []).append(field_name)

    configs_by_type = await load_governing_scan_configs_by_type(
        session, project_id=project_id, event_type_ids=list(by_event_type)
    )
    blocked: dict[tuple[uuid.UUID, str], list[ScanConfig]] = {}
    for event_type_id, field_names in by_event_type.items():
        configs = configs_by_type.get(event_type_id, [])
        if not configs:
            continue
        for field_name in field_names:
            naming = configs_naming_column(configs, field_name)
            if naming:
                blocked[(event_type_id, field_name)] = naming
    return blocked


async def scan_configs_binding_event_types(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    event_type_ids: Sequence[uuid.UUID],
) -> dict[uuid.UUID, list[ScanConfig]]:
    """Return scan configs directly bound to ``event_type_ids`` in ``project_id``.

    Called before event-type delete or branch merge because ``ON DELETE SET NULL``
    leaves bound scans collecting into nothing. Scoped to ``project_id`` so 409
    details never expose another project's scans; empty dict means clear.
    """
    wanted = list(dict.fromkeys(event_type_ids))
    if not wanted:
        return {}
    rows = (
        (
            await session.execute(
                select(ScanConfig)
                .where(
                    ScanConfig.project_id == project_id,
                    ScanConfig.event_type_id.in_(wanted),
                )
                .order_by(ScanConfig.name, ScanConfig.id)
            )
        )
        .scalars()
        .all()
    )
    bound: dict[uuid.UUID, list[ScanConfig]] = {}
    for row in rows:
        if row.event_type_id is not None:
            bound.setdefault(row.event_type_id, []).append(row)
    return bound


def event_type_binding_conflict_detail(
    *,
    configs: Sequence[ScanConfig],
    lead: str,
    then: str,
) -> str:
    """Build the shared 409 detail for event-type delete and branch merge.

    Say "scan", not "scan config": the web UI shows this text verbatim.
    ``frontend/src/scan-docs-agreement.test.ts`` does not read backend strings, so it
    cannot catch a wrong word here.
    """
    named = "; ".join(f"'{config.name}'" for config in configs)
    one = len(configs) == 1
    counted = f"{len(configs)} scan" if one else f"{len(configs)} scans"
    consequence = (
        "that scan would collect into nothing" if one else "those scans would collect into nothing"
    )
    instruction = (
        "Point the scan at another event type, give it an Event name column so it "
        "discovers its types from the data, or delete it"
        if one
        else "Point those scans at another event type, give them an Event name column so "
        "they discover their types from the data, or delete them"
    )
    return (
        f"{lead} It is collected into by {counted}: {named}. Deleting it leaves "
        f"the binding empty — {consequence}. {instruction}, then {then}."
    )


def name_format_conflict_detail(
    *,
    field_name: str,
    configs: Sequence[ScanConfig],
    lead: str,
    then: str,
) -> str:
    """Build the shared 409 detail for field delete, drift accept, and branch merge.

    Uses "scan" (never "scan config") with explicit singular/plural agreement to
    match web UI vocabulary, enforced by
    ``backend/src/tripl/tests/test_name_format_conflict_vocabulary.py``.
    """
    named = "; ".join(f"'{config.name}' ({config.event_name_format})" for config in configs)
    one = len(configs) == 1
    counted = f"{len(configs)} scan" if one else f"{len(configs)} scans"
    # The later clauses must agree with the count too, or a message naming two scans
    # tells the reader to edit "the scan".
    subject = (
        "the scan cannot build an event name" if one else "those scans cannot build event names"
    )
    instruction = (
        "Edit the scan's Event name format so it no longer references this column"
        if one
        else "Edit their Event name formats so they no longer reference this column"
    )
    return (
        f"{lead} The field '{field_name}' is used by the event name format of "
        f"{counted}: {named}. Without it {subject} "
        "and every collection fails with 'the event name format references "
        f"unknown keys'. {instruction}, then {then}."
    )
