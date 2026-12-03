"""Generating (or exporting) from a plan branch merged into current main.

A plan branch is a copy of main from when it opened, so code generated from it
as it stands lacks what main gained since: an event main added later, a value
main allowed later. ``tripl codegen`` and ``tripl export`` therefore ask the
instance for an open plan branch merged into main as main is now
(``?merge_with_main=true`` on ``/plan/export``), the plan ``tripl check``
judges a branch against (``check/merged.py``): what the branch changed comes
from the branch, everything else from current main. Nothing else asks for it:
main has nothing to merge, and a merged or closed branch is read as it ended.

The instance says what it did in the export's ``merged_with_main``; an
instance older than the parameter leaves it out and exports the branch as it
stands, and the run says so in a note rather than failing.
"""

from __future__ import annotations

from tripl_cli.check import merged as merged_mod
from tripl_cli.check.model import MERGE_BRANCH_ENDED, MERGE_SERVER_TOO_OLD, MergedWithMain
from tripl_cli.model import JsonDict
from tripl_cli.render import plural

UPDATE_FROM_MAIN = merged_mod.UPDATE_FROM_MAIN


def read(
    branch_id: str | None, requested: str | None, working: bool, payload: JsonDict
) -> MergedWithMain | None:
    """What the instance did with ``merge_with_main``, as ``tripl check`` reports it.

    ``None`` when the read named no plan branch, or fell back to main. A merged
    or closed branch was not asked about: ``branch_ended``. An open one
    (``working``) that the answer says nothing about was exported by an
    instance older than the parameter: ``server_too_old``.
    """
    if branch_id is None or requested is None:
        return None
    if not working:
        return merged_mod.branch_ended()
    said = merged_mod.read([payload])
    return said if said is not None else merged_mod.server_too_old(None)


def lines(branch: str, merged: MergedWithMain, *, verb: str) -> list[str]:
    """What a run says about the merge: nothing when the branch is level with main.

    ``verb`` is what the run did with the plan: ``generated`` or ``exported``.
    """
    if not merged.used:
        note = _not_merged(branch, merged, verb)
        return [] if note is None else [note]
    said: list[str] = []
    if merged.behind_main:
        said.append(
            f"Plan branch {branch}: {verb} as it will be once merged into main "
            "(main changed since the branch opened)."
        )
    if merged.conflicts:
        said.append(
            f"Plan branch {branch} and main both changed "
            f"{plural(len(merged.conflicts), 'field')} since the branch opened; this run "
            f"{verb} the branch's version unless a choice is stored on the branch. Settle "
            f"them in {UPDATE_FROM_MAIN} before the branch merges:"
        )
        listed = merged.conflicts[: merged_mod.MAX_LISTED]
        said.extend(f"  - {merged_mod.describe(conflict)}" for conflict in listed)
        more = len(merged.conflicts) - len(listed)
        if more > 0:
            said.append(f"  - and {more} more (see --json).")
    return said


def _not_merged(branch: str, merged: MergedWithMain, verb: str) -> str | None:
    if merged.unavailable in (merged_mod.UNAVAILABLE_MAIN, MERGE_BRANCH_ENDED):
        return None
    if merged.unavailable == MERGE_SERVER_TOO_OLD:
        return (
            f"This instance cannot read plan branch {branch} merged with main, so it was "
            f"{verb} as it stands: if main changed since the branch opened, what main gained "
            f"is missing. {UPDATE_FROM_MAIN} on the branch fixes that, or upgrade the instance."
        )
    note = (
        f"Plan branch {branch} was {verb} as it stands, not merged with main: "
        f"{merged_mod.why_not_merged(merged, 'merged with current main')}."
    )
    if merged.behind_main:
        note += " Main changed since the branch opened, so what main gained is missing."
    return note


def document(merged: MergedWithMain | None) -> JsonDict | None:
    """``merged_with_main`` in a ``--json`` document, as ``tripl check --json`` has it."""
    return None if merged is None else merged_mod.document(merged)
