"""A plan-branch run judged against the branch merged into current main.

A plan branch is a copy of main from when it opened. Checked as it stands, it
lacks what main gained since: a call to an event main added later, or a value
main allowed later, fails against it. So ``tripl check`` asks the instance for
the branch merged into main as main is now (``?merge_with_main=true`` on
``/plan/validate``): what the branch changed comes from the branch, everything
else from current main. The merge is the instance's own (the engine behind
"Update from main", read-only); the CLI only reads back what it did and says it.

Where both sides changed one field, the merged plan holds the branch's version
unless a choice is stored on the branch. Each such field is listed, to settle
before the branch merges.

An instance older than the merge ignores the parameter and judges the calls
against the branch as it stands. The run then reads the branch's diff once to
learn whether main moved since the branch opened, and says that "Update from
main" (or an upgrade) fixes the errors that can cause.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from tripl_cli.api import plan_validation
from tripl_cli.check.model import (
    MERGE_BRANCH_ENDED,
    MERGE_SERVER_TOO_OLD,
    CheckReport,
    MergeConflict,
    MergedWithMain,
)
from tripl_cli.model import JsonDict, as_list, text_of
from tripl_cli.render import plural

# The merge reads the base, main and the branch in full, so a request that asks
# for it takes several times longer than one that does not: on a large plan,
# longer than the default per-request timeout. Those requests wait at least
# this long; a larger ``--timeout`` still wins.
MERGE_TIMEOUT_SECONDS = plan_validation.MERGE_TIMEOUT_SECONDS

# How many conflicting fields the text and Markdown outputs list; the JSON
# document lists every one.
MAX_LISTED = 10

PRESENCE_FIELD = "@presence"
KIND_PRESENCE = "presence"
KIND_IDENTITY_CLASH = "identity_clash"
TAKEN_MAIN = "main"
TAKEN_BOTH = "both"
ENTITY_EVENT = "event"
FIELD_STATUS = "status"

UNAVAILABLE_MAIN = "main"
UNAVAILABLE_NO_BASE = "no_base"
UNAVAILABLE_INCOMPLETE_BASE = "incomplete_base"
UNAVAILABLE_UPDATE_BLOCKED = "update_blocked"

UPDATE_FROM_MAIN = '"Update from main"'


def read(answered: Sequence[JsonDict]) -> MergedWithMain | None:
    """What the instance did with ``merge_with_main``, from each batch's ``plan``.

    ``None`` when no answer says: an instance older than the parameter. Every
    batch of one run asks for the same merge, so the first answer stands. One
    that names another hash of main, or that merged where the first did not
    (or the other way round, or for another reason), says main changed during
    the run: an "unavailable" answer names no hash, so the hashes alone would
    miss a batch judged against the branch as it stands.
    """
    said = [
        report
        for report in (plan_validation.merged_with_main(plan) for plan in answered)
        if report is not None
    ]
    if not said:
        return None
    first = said[0]
    hashes = {text_of(report, "main_hash") for report in said} - {None}
    outcomes = {(report.get("used") is True, text_of(report, "unavailable")) for report in said}
    behind = first.get("behind_main")
    return MergedWithMain(
        used=first.get("used") is True,
        unavailable=text_of(first, "unavailable"),
        message=text_of(first, "message"),
        behind_main=behind if isinstance(behind, bool) else None,
        conflicts=tuple(
            _conflict(raw) for raw in as_list(first.get("conflicts")) if isinstance(raw, dict)
        ),
        main_changed=len(hashes) > 1 or len(outcomes) > 1,
    )


def server_too_old(behind_main: bool | None) -> MergedWithMain:
    """The instance ignored ``merge_with_main``: it judged the branch as it stands."""
    return MergedWithMain(used=False, unavailable=MERGE_SERVER_TOO_OLD, behind_main=behind_main)


def branch_ended() -> MergedWithMain:
    """A merged or closed branch is a frozen record: there is no merge to ask for."""
    return MergedWithMain(used=False, unavailable=MERGE_BRANCH_ENDED)


def _conflict(raw: JsonDict) -> MergeConflict:
    affects = raw.get("affects_check")
    return MergeConflict(
        entity_type=text_of(raw, "entity_type") or "",
        name=text_of(raw, "name") or "",
        label=text_of(raw, "label") or text_of(raw, "name") or "",
        field=text_of(raw, "field") or "",
        kind=text_of(raw, "kind") or "",
        taken=text_of(raw, "taken") or "",
        parent=text_of(raw, "parent"),
        stored_choice=raw.get("stored_choice") is True,
        affects_check=affects if isinstance(affects, bool) else True,
    )


def document(merged: MergedWithMain) -> JsonDict:
    """``plan_branch.merged_with_main`` in ``check --json``."""
    return {
        "used": merged.used,
        "unavailable": merged.unavailable,
        "message": merged.message,
        "behind_main": merged.behind_main,
        "main_changed": merged.main_changed,
        "conflicts": [
            {
                "entity_type": conflict.entity_type,
                "name": conflict.name,
                "label": conflict.label,
                "parent": conflict.parent,
                "field": conflict.field,
                "kind": conflict.kind,
                "taken": conflict.taken,
                "stored_choice": conflict.stored_choice,
                "affects_check": conflict.affects_check,
            }
            for conflict in merged.conflicts
        ],
    }


def report_lines(report: CheckReport, code: Callable[[str], str] = str) -> list[str]:
    """``lines`` for a finished run; empty when it read no working plan branch."""
    if report.merged_with_main is None or report.branch_id is None:
        return []
    name = report.branch_name or report.branch_requested or report.branch_id
    return lines(name, report.merged_with_main, code=code)


def lines(branch: str, merged: MergedWithMain, *, code: Callable[[str], str] = str) -> list[str]:
    """What a run says about the merge: nothing when the branch was checked as main will hold it.

    ``code`` formats a plan name (the Markdown summary puts it in backticks).
    """
    said: list[str] = []
    if merged.used:
        if merged.behind_main:
            said.append(
                f"Plan branch {code(branch)}: checked as it will be once merged into main "
                "(main changed since the branch opened)."
            )
        said.extend(_conflict_lines(branch, merged.conflicts, code))
    else:
        note = _not_merged(branch, merged, code)
        if note is not None:
            said.append(note)
    if merged.main_changed:
        said.append(
            "Main changed while this run was checking, so not every call was judged against "
            "the same main; run it again for one verdict."
        )
    return said


def _conflict_lines(
    branch: str, conflicts: Sequence[MergeConflict], code: Callable[[str], str]
) -> list[str]:
    if not conflicts:
        return []
    read_here = [conflict for conflict in conflicts if conflict.affects_check]
    head = (
        f"Plan branch {code(branch)} and main both changed "
        f"{plural(len(conflicts), 'field')} since the branch opened"
    )
    settle = f"settle them in {UPDATE_FROM_MAIN} before the branch merges"
    if not read_here:
        return [f"{head}, none that this check reads; {settle} (see --format json)."]
    which = "all" if len(read_here) == len(conflicts) else str(len(read_here))
    said = [
        f"{head}, {which} read by this check, which used the branch's version unless a "
        f"choice is stored on the branch; {settle}:"
    ]
    said.extend(f"  - {describe(conflict, code)}" for conflict in read_here[:MAX_LISTED])
    more = len(read_here) - MAX_LISTED
    if more > 0:
        said.append(f"  - and {more} more (see --format json).")
    return said


def describe(conflict: MergeConflict, code: Callable[[str], str] = str) -> str:
    """One conflicting field in words: what, where, and whose version the merged plan holds."""
    what = conflict.entity_type.replace("_", " ")
    where = f" in {code(conflict.parent)}" if conflict.parent else ""
    if conflict.kind == KIND_PRESENCE or conflict.field == PRESENCE_FIELD:
        change = "deleted on one side, changed on the other"
    elif conflict.kind == KIND_IDENTITY_CLASH:
        change = f"has the same {conflict.field} as a row main added"
    else:
        change = conflict.field
    taken = ""
    if conflict.taken == TAKEN_MAIN and _is_event_status(conflict):
        # The merge's own rule, whatever was chosen: it never lands an archive
        # or a status ranked below main's.
        taken = " (main's version: the merge keeps main's status)"
    elif conflict.taken == TAKEN_MAIN:
        taken = " (main's version, as chosen on the branch)"
    elif conflict.taken == TAKEN_BOTH:
        taken = " (both kept)"
    return f"{what} {code(conflict.label)}{where}: {change}{taken}"


def _is_event_status(conflict: MergeConflict) -> bool:
    return conflict.entity_type == ENTITY_EVENT and conflict.field == FIELD_STATUS


def why_not_merged(merged: MergedWithMain, fresh: str = "checked against current main") -> str:
    """Why the instance read the branch as it stands, in words.

    ``fresh`` is what happens to a new branch with the same changes, in the
    words of the command that says it.
    """
    why = {
        UNAVAILABLE_NO_BASE: "it has no record of the main it was opened from",
        UNAVAILABLE_INCOMPLETE_BASE: (
            "it was opened before tripl kept a complete copy of the main it started from; "
            f"a new branch with the same changes is {fresh}"
        ),
        UNAVAILABLE_UPDATE_BLOCKED: (
            "main changed a row the branch holds more than once under one name; resolve "
            f"that in {UPDATE_FROM_MAIN}"
        ),
    }.get(merged.unavailable or "")
    if why is None:
        why = merged.message.rstrip(".") if merged.message else "the instance did not say why"
    return why


def _not_merged(branch: str, merged: MergedWithMain, code: Callable[[str], str]) -> str | None:
    """Why the branch was checked as it stands, when that can matter; None when it cannot."""
    name = code(branch)
    reason = merged.unavailable
    if reason in (UNAVAILABLE_MAIN, MERGE_BRANCH_ENDED):
        # Main itself, or a frozen record the branch-ended warning already covers.
        return None
    if reason == MERGE_SERVER_TOO_OLD:
        if merged.behind_main is False:
            return None
        if merged.behind_main:
            return (
                f"Plan branch {name} is behind main, and this instance cannot check a branch "
                "merged with main: what main gained since the branch opened can show up here "
                f"as errors. {UPDATE_FROM_MAIN} on the branch fixes that, or upgrade the "
                "instance."
            )
        return (
            f"This instance cannot check plan branch {name} merged with main, so it was "
            "checked as it stands: if main changed since the branch opened, what main gained "
            f"can show up here as errors. {UPDATE_FROM_MAIN} on the branch fixes that, or "
            "upgrade the instance."
        )
    why = why_not_merged(merged)
    note = f"Plan branch {name} was checked as it stands, not merged with main: {why}."
    if merged.behind_main:
        note += (
            " Main changed since the branch opened, so what main gained can show up here as errors."
        )
    return note
