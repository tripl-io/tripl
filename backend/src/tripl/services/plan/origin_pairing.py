"""Pair two plan snapshots row by row: origin id first, natural key second.

Events and relations have no uniqueness on their natural keys, so pairing uses
ids first: ``ref_of_new`` returns ``origin_id`` for a branch row or the row's
own id on main, matched against ``id_of_old``. Rows not placed by id fall back
to natural key only when each side has exactly one unplaced row for that key.
If both sides have unplaced rows under a key and one has several, the key is
``ambiguous``. With ``unplaced_are_new`` such rows are removed and added instead.
Pass it only when the new side records every origin it has (for a branch,
``PlanBranch.origin_ids_complete``): otherwise a merge would delete and recreate
untouched namesakes. Pure over snapshot dicts.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Pairing[OldT, NewT]:
    """Row correspondence between an old side and a new side.

    ``pairs`` matched by id or unique natural key under the same key. ``renamed``
    matched by id under different keys. ``added`` and ``removed`` have no match.
    ``ambiguous`` holds natural keys with multiple unplaced rows on a side.
    """

    pairs: list[tuple[OldT, NewT]] = field(default_factory=list)
    renamed: list[tuple[OldT, NewT]] = field(default_factory=list)
    added: list[NewT] = field(default_factory=list)
    removed: list[OldT] = field(default_factory=list)
    ambiguous: dict[Hashable, tuple[list[OldT], list[NewT]]] = field(default_factory=dict)


def pair_rows[OldT, NewT](
    old_rows: Sequence[OldT],
    new_rows: Sequence[NewT],
    *,
    key_of_old: Callable[[OldT], Hashable],
    key_of_new: Callable[[NewT], Hashable],
    id_of_old: Callable[[OldT], object],
    ref_of_new: Callable[[NewT], object],
    unplaced_are_new: bool = False,
) -> Pairing[OldT, NewT]:
    """Pair ``new_rows`` to ``old_rows`` — see the module docstring."""
    result: Pairing[OldT, NewT] = Pairing()
    old_by_id: dict[object, OldT] = {}
    # A payload is data, not a schema: should it list one id twice, the id
    # places neither row and both fall to the natural key.
    repeated_ids: set[object] = set()
    for old in old_rows:
        old_id = id_of_old(old)
        if old_id is None:
            continue
        if old_id in old_by_id:
            repeated_ids.add(old_id)
        old_by_id[old_id] = old
    claimed: set[object] = set()
    placed_new: set[int] = set()
    for index, new in enumerate(new_rows):
        ref = ref_of_new(new)
        if ref is None or ref in claimed or ref in repeated_ids or ref not in old_by_id:
            continue
        old = old_by_id[ref]
        claimed.add(ref)
        placed_new.add(index)
        if key_of_old(old) == key_of_new(new):
            result.pairs.append((old, new))
        else:
            result.renamed.append((old, new))

    unplaced_old: dict[Hashable, list[OldT]] = {}
    for old in old_rows:
        if id_of_old(old) in claimed:
            continue
        unplaced_old.setdefault(key_of_old(old), []).append(old)
    unplaced_new: dict[Hashable, list[NewT]] = {}
    for index, new in enumerate(new_rows):
        if index in placed_new:
            continue
        unplaced_new.setdefault(key_of_new(new), []).append(new)

    for key in {**unplaced_old, **unplaced_new}:
        olds = unplaced_old.get(key, [])
        news = unplaced_new.get(key, [])
        if not olds:
            result.added.extend(news)
        elif not news:
            result.removed.extend(olds)
        elif len(olds) == 1 and len(news) == 1:
            result.pairs.append((olds[0], news[0]))
        elif unplaced_are_new:
            result.removed.extend(olds)
            result.added.extend(news)
        else:
            result.ambiguous[key] = (olds, news)
    return result


def snapshot_ref(item: dict[str, Any]) -> object:
    """The main row a snapshot entry stands for: its origin, else itself."""
    return item.get("origin_id") or item.get("id")


def snapshot_id(item: dict[str, Any]) -> object:
    """The id a snapshot entry recorded, for the old side of a pairing."""
    return item.get("id")
