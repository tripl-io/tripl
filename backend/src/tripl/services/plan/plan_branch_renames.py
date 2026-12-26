from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from tripl.schemas.plan_branch import PlanDiffRename
from tripl.schemas.plan_revision import PlanEntityType

# A natural key is the row's rename scope followed by its name:
# ``("track", "purchase:success")`` for an event, ``("variant",)`` for a
# variable. A rename moves the LAST component and nothing else, so the boundary
# a rename may not cross is exactly ``key[:-1]`` and needs no second argument.
# Moving an event to another event type therefore reads as what it is — not a
# rename — and never pairs.
NaturalKey = tuple[str, ...]


def _sole_key_by_identity[KeyT: NaturalKey](
    side: Mapping[KeyT, str | None],
) -> dict[tuple[NaturalKey, str], KeyT]:
    """Return ``(scope, source_name)`` keys appearing exactly once on ``side``.

    Drops duplicate identities rather than guessing: stored base snapshots can
    still hold duplicates even though live tables enforce
    ``uq_variable_project_source_name`` and ``uq_event_scan_identity``.
    """
    keys_by_identity: dict[tuple[NaturalKey, str], list[KeyT]] = {}
    for key, source_name in side.items():
        # Nullable by design — "rows created outside a scan" — so two unrelated
        # rows can both be empty and neither identifies anything. Pairing on
        # absence would fuse arbitrary rows.
        if not source_name:
            continue
        keys_by_identity.setdefault((key[:-1], source_name), []).append(key)
    return {identity: keys[0] for identity, keys in keys_by_identity.items() if len(keys) == 1}


def pair_renames[KeyT: NaturalKey](
    base: Mapping[KeyT, str | None],
    main: Mapping[KeyT, str | None],
    branch: Mapping[KeyT, str | None],
    *,
    vacate_removed: bool = False,
) -> dict[KeyT, KeyT]:
    """Map main's old keys to the branch keys they were renamed to, by ``source_name``.

    A missed pair makes the merge delete and recreate main's row, which cascades
    ``variable_values``, drift rows and ``event_changes`` and nulls
    ``event_metrics.event_id``. A wrong pair writes onto another row, so an identity
    that is missing, repeated on one side or changed on main is never paired.
    Swaps and rotations do pair. A move onto a name that a staying main row holds is
    refused. ``vacate_removed`` allows it when the branch deleted that row: main's row
    must keep its non-empty base ``source_name`` and no branch row may carry it.
    """
    # Narrow main to base keys before counting identities: a row main added after
    # the branch was cut would make an identity look repeated and block its rename.
    # The branch stays whole so that cycles pair. The destination check below reads
    # all of ``main``, because an added row still holds its name.
    main_by_identity = _sole_key_by_identity(
        {key: source_name for key, source_name in main.items() if key in base}
    )
    branch_by_identity = _sole_key_by_identity(branch)

    moves: dict[KeyT, KeyT] = {}
    for identity, old_key in main_by_identity.items():
        new_key = branch_by_identity.get(identity)
        if new_key is None or new_key == old_key or old_key not in base:
            continue
        # Require base[old_key] to match main's identity; otherwise main reused
        # this key for another row since the cut and pairing would undo main's rename.
        if base[old_key] != identity[1]:
            continue
        moves[old_key] = new_key

    # A destination is free either because main has nothing there or because the
    # row that is there is itself moving away. Removing a move makes its source a
    # staying row, which can block another move, so this runs to a fixed point.
    branch_identities = {
        (key[:-1], source_name) for key, source_name in branch.items() if source_name
    }

    def vacated(key: KeyT) -> bool:
        occupant = main.get(key)
        return (
            vacate_removed
            and bool(occupant)
            and key in base
            and base[key] == occupant
            and (key[:-1], occupant) not in branch_identities
        )

    while blocked := [
        old for old, new in moves.items() if new in main and new not in moves and not vacated(new)
    ]:
        for old in blocked:
            del moves[old]
    return moves


def _variable_identities(payload: Mapping[str, Any]) -> dict[tuple[str, ...], str | None]:
    """A plan snapshot's variables as ``pair_renames`` wants them."""
    return {(item["name"],): item.get("source_name") for item in payload.get("variables", [])}


def _event_identities(payload: Mapping[str, Any]) -> dict[tuple[str, ...], str | None]:
    return {
        (item["event_type_name"], item["name"]): item.get("source_name")
        for item in payload.get("events", [])
    }


# Only variables and events carry ``source_name`` and survive renames in merge.
# Key shapes must match ``compute_plan_diff_entries`` so membership checks in
# ``snapshot_rename_pairs`` match the diff's split entries.
_PAIRED_ENTITY_TYPES: tuple[
    tuple[PlanEntityType, Callable[[Mapping[str, Any]], dict[tuple[str, ...], str | None]]], ...
] = (
    ("variable", _variable_identities),
    ("event", _event_identities),
)


def snapshot_rename_pairs(
    base_payload: Mapping[str, Any],
    main_payload: Mapping[str, Any],
    branch_payload: Mapping[str, Any],
) -> list[PlanDiffRename]:
    """Return the renames that the diff shows as a removal plus an addition.

    Must not report a rename the merge (``plan_merge``) would write as a delete plus an
    insert: the diff would hide the loss of the row's observed values and drift rows.
    Reads main too, because a name that a staying main row holds blocks the pair here.
    Swaps and rotations are left out: the diff shows them as ``changed`` entries.
    """
    pairs: list[PlanDiffRename] = []
    for entity_type, identities_of in _PAIRED_ENTITY_TYPES:
        base = identities_of(base_payload)
        branch = identities_of(branch_payload)
        # The merge moves a variable onto the name of one the branch deleted;
        # onto a deleted event's it needs no such rule, names being free there.
        renames = pair_renames(
            base,
            identities_of(main_payload),
            branch,
            vacate_removed=entity_type == "variable",
        )
        for old_key, new_key in renames.items():
            if old_key in branch or new_key in base:
                continue
            pairs.append(
                PlanDiffRename(
                    entity_type=entity_type,
                    # ``pair_renames`` never crosses ``key[:-1]``, so both halves
                    # share a parent and either one names it.
                    parent=old_key[0] if len(old_key) > 1 else None,
                    removed_name=old_key[-1],
                    added_name=new_key[-1],
                )
            )
    # Sorted so the response does not reorder between two identical requests
    # merely because a dict was built in a different order.
    return sorted(pairs, key=lambda pair: (pair.entity_type, pair.parent or "", pair.removed_name))
