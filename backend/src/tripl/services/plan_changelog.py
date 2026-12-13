"""A readable changelog between two plan snapshots.

Pure functions over the ``PlanDiffEntry`` list that
``plan_revision_service.compute_plan_diff_entries`` produces: no database, no
network. ``build_changelog`` groups the entries into renamed / deprecated /
removed / added / changed items in one deterministic order; ``render_markdown``
and ``render_slack`` turn them into text.

Plan strings (names, parents, field values) are user-controlled, so both
renderers escape every one of them, and free text such as a description or a
title is named in the changelog but never quoted.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from tripl.alert_templates import ALERT_MESSAGE_FORMAT_SLACK_MRKDWN, escape_alert_value
from tripl.schemas.plan_revision import (
    PlanChangeKind,
    PlanChangelogItem,
    PlanDiffEntry,
    PlanEntityType,
    PlanFieldChange,
)

#: Section order in every rendering.
SECTION_ORDER: tuple[PlanChangeKind, ...] = (
    "renamed",
    "deprecated",
    "removed",
    "added",
    "changed",
)
_SECTION_TITLES: dict[str, str] = {
    "renamed": "Renamed",
    "deprecated": "Deprecated",
    "removed": "Removed",
    "added": "Added",
    "changed": "Changed",
}
#: Group order inside a section, and the heading of each group.
GROUP_ORDER: tuple[PlanEntityType, ...] = (
    "event_type",
    "event",
    "field_definition",
    "variable",
    "meta_field",
    "relation",
)
_GROUP_TITLES: dict[str, str] = {
    "event_type": "Event types",
    "event": "Events",
    "field_definition": "Fields",
    "variable": "Properties",
    "meta_field": "Meta fields",
    "relation": "Relations",
}
_SINGULAR: dict[str, str] = {
    "event_type": "event type",
    "event": "event",
    "field_definition": "field",
    "variable": "property",
    "meta_field": "meta field",
    "relation": "relation",
}

#: Fields whose before and after values are short and safe to show.
_VALUE_FIELDS = frozenset(
    {
        "field_type",
        "variable_type",
        "is_required",
        "status",
        "allow_multiple",
        "relation_type",
        "sunset_at",
        "superseded_by",
    }
)
_VALUE_MAX = 80
_MEMBERS_MAX = 10
_NAME_MAX = 200

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f  ]+")
_MD_SPECIAL_RE = re.compile(r"([\\`*_{}\[\]()#+\-.!|<>~$&:@])")


def _single_line(value: object, limit: int) -> str:
    text = _CONTROL_RE.sub(" ", "" if value is None else str(value)).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _shown_value(value: object) -> str:
    if value is None or value == "":
        return "(none)"
    if isinstance(value, bool):
        return "true" if value else "false"
    return _single_line(value, _VALUE_MAX)


def _change_detail(change: PlanFieldChange) -> str:
    if change.field in _VALUE_FIELDS:
        return f"{change.field}: {_shown_value(change.before)} → {_shown_value(change.after)}"
    if change.items:
        marks = {"added": "+", "removed": "-", "changed": "~"}
        shown = [
            f"{marks.get(member.kind, '~')}{_single_line(member.key, _VALUE_MAX)}"
            for member in change.items[:_MEMBERS_MAX]
        ]
        extra = len(change.items) - len(shown)
        if extra > 0:
            shown.append(f"+{extra} more")
        return f"{change.field}: {', '.join(shown)}"
    return f"{change.field} changed"


def _status_after(entry: PlanDiffEntry) -> tuple[object, object] | None:
    for change in entry.field_changes:
        if change.field == "status":
            return change.before, change.after
    return None


def _is_deprecation(entry: PlanDiffEntry) -> bool:
    if entry.kind != "changed" or entry.entity_type != "event":
        return False
    status = _status_after(entry)
    return status is not None and status[1] == "deprecated" and status[0] != "deprecated"


def _sort_key(item: PlanChangelogItem) -> tuple[str, str, str]:
    return (item.parent or "", item.name, item.previous_name or "")


def _item(
    entry: PlanDiffEntry,
    kind: PlanChangeKind,
    *,
    previous_name: str | None = None,
    details: list[str] | None = None,
) -> PlanChangelogItem:
    return PlanChangelogItem(
        entity_type=entry.entity_type,
        kind=kind,
        name=_single_line(entry.name, _NAME_MAX),
        parent=_single_line(entry.parent, _NAME_MAX) if entry.parent is not None else None,
        previous_name=previous_name,
        details=details or [],
    )


_PAIR_SKIP_KEYS = frozenset({"name", "event_type_name"})


def _pair_details(old: PlanDiffEntry, new: PlanDiffEntry) -> tuple[list[str], bool]:
    """Detail lines for what else changed on a paired entity, and whether it was deprecated."""
    before, after = old.before or {}, new.after or {}
    details: list[str] = []
    deprecated = False
    for key in sorted(set(before) | set(after)):
        if key in _PAIR_SKIP_KEYS or before.get(key) == after.get(key):
            continue
        if key == "status" and after.get(key) == "deprecated" and new.entity_type == "event":
            deprecated = True
            continue
        details.append(
            _change_detail(PlanFieldChange(field=key, before=before.get(key), after=after.get(key)))
        )
    return details, deprecated


def _paired_items(
    old: PlanDiffEntry, new: PlanDiffEntry, renamed_types: dict[str, str]
) -> list[PlanChangelogItem]:
    """The same entity (same id) on both sides: renamed, moved, or only re-parented."""
    details, deprecated = _pair_details(old, new)
    renamed = old.name != new.name
    if old.parent != new.parent and renamed_types.get(old.parent or "") != new.parent:
        details.insert(0, f"moved from {_single_line(old.parent, _NAME_MAX) or '(none)'}")
    if not renamed:
        # Only the parent's own rename moved it: nothing happened to this entity.
        if not details and not deprecated:
            return []
        if deprecated:
            return [_item(new, "deprecated", details=details)]
        return [_item(new, "changed", details=details)]
    previous = _single_line(old.name, _NAME_MAX)
    return [
        _item(
            new, "deprecated" if deprecated else "renamed", previous_name=previous, details=details
        )
    ]


def build_changelog(
    entries: Iterable[PlanDiffEntry],
) -> tuple[list[PlanChangelogItem], dict[str, int], int]:
    """Items in section, group and name order, the five counts, and the housekeeping count.

    A rename is a removed and an added entry that share an entity type and a
    non-null entity id, whatever their parents (a merge renames the row in place, so main
    keeps its id). A deprecation is a changed event whose status ends at
    ``deprecated``.
    """
    housekeeping = 0
    removed: dict[tuple[str, str], PlanDiffEntry] = {}
    added: list[PlanDiffEntry] = []
    others: list[PlanDiffEntry] = []
    for entry in entries:
        if entry.housekeeping:
            housekeeping += 1
            continue
        if entry.kind == "removed" and entry.entity_id is not None:
            removed[(entry.entity_type, entry.entity_id)] = entry
        elif entry.kind == "added":
            added.append(entry)
        else:
            others.append(entry)

    # Pair first, so a renamed event type is known before its children are read.
    pairs: list[tuple[PlanDiffEntry, PlanDiffEntry]] = []
    unpaired: list[PlanDiffEntry] = []
    for entry in added:
        old = (
            removed.pop((entry.entity_type, entry.entity_id), None)
            if entry.entity_id is not None
            else None
        )
        if old is None:
            unpaired.append(entry)
        else:
            pairs.append((old, entry))
    renamed_types = {
        old.name: new.name
        for old, new in pairs
        if new.entity_type == "event_type" and old.name != new.name
    }

    items: list[PlanChangelogItem] = []
    for entry in unpaired:
        items.append(_item(entry, "added"))
    for old, new in pairs:
        items.extend(_paired_items(old, new, renamed_types))
    for entry in removed.values():
        items.append(_item(entry, "removed"))
    # A removed entry with no id never entered ``removed`` above.
    for entry in others:
        if entry.kind == "removed":
            items.append(_item(entry, "removed"))
        elif _is_deprecation(entry):
            details = [
                _change_detail(change) for change in entry.field_changes if change.field != "status"
            ]
            items.append(_item(entry, "deprecated", details=details))
        else:
            items.append(
                _item(entry, "changed", details=[_change_detail(c) for c in entry.field_changes])
            )

    section_rank = {kind: index for index, kind in enumerate(SECTION_ORDER)}
    group_rank = {kind: index for index, kind in enumerate(GROUP_ORDER)}
    items.sort(
        key=lambda item: (section_rank[item.kind], group_rank[item.entity_type], *_sort_key(item))
    )
    summary: dict[str, int] = {kind: 0 for kind in SECTION_ORDER}
    for item in items:
        summary[item.kind] += 1
    return items, summary, housekeeping


def _grouped(
    items: Sequence[PlanChangelogItem],
) -> list[tuple[PlanChangeKind, list[tuple[PlanEntityType, list[PlanChangelogItem]]]]]:
    sections = []
    for kind in SECTION_ORDER:
        groups = []
        for entity_type in GROUP_ORDER:
            rows = [i for i in items if i.kind == kind and i.entity_type == entity_type]
            if rows:
                groups.append((entity_type, rows))
        if groups:
            sections.append((kind, groups))
    return sections


# --- Markdown ---------------------------------------------------------------


def escape_markdown(value: object) -> str:
    """Plain text made safe to place in Markdown.

    Control characters and newlines become spaces (so a name cannot start a new
    block), then every Markdown special character is backslash-escaped.
    """
    text = _CONTROL_RE.sub(" ", "" if value is None else str(value))
    return _MD_SPECIAL_RE.sub(r"\\\1", text)


def _markdown_line(item: PlanChangelogItem) -> str:
    name = f"**{escape_markdown(item.name)}**"
    if item.previous_name is not None:
        name = f"{escape_markdown(item.previous_name)} → {name}"
    where = f" (in {escape_markdown(item.parent)})" if item.parent else ""
    line = f"- {name}{where}"
    if item.details:
        line += ": " + "; ".join(escape_markdown(detail) for detail in item.details)
    return line


def _counts_line(summary: dict[str, int]) -> str:
    parts = [f"{summary[kind]} {kind}" for kind in SECTION_ORDER if summary.get(kind)]
    return ", ".join(parts)


def render_markdown(
    items: Sequence[PlanChangelogItem],
    summary: dict[str, int],
    *,
    housekeeping_count: int = 0,
    title: str = "Plan changes",
) -> str:
    if not items:
        lines = ["No changes."]
    else:
        lines = [f"# {escape_markdown(title)}", "", _counts_line(summary)]
        for kind, groups in _grouped(items):
            lines += ["", f"## {_SECTION_TITLES[kind]}"]
            for entity_type, rows in groups:
                lines += ["", f"### {_GROUP_TITLES[entity_type]}", ""]
                lines += [_markdown_line(row) for row in rows]
    if housekeeping_count:
        lines += ["", f"{housekeeping_count} automatic housekeeping changes are not listed."]
    return "\n".join(lines) + "\n"


# --- Slack ------------------------------------------------------------------

SLACK_MAX_CHARS = 3000
SLACK_MAX_LINES_PER_SECTION = 15


def _slack_text(value: object) -> str:
    return escape_alert_value(
        _CONTROL_RE.sub(" ", "" if value is None else str(value)), ALERT_MESSAGE_FORMAT_SLACK_MRKDWN
    )


def _slack_code(value: object) -> str:
    """A name in a code span, so ``*x*`` or ``_x_`` cannot format the message."""
    return "`" + _slack_text(value).replace("`", "'") + "`"


def _slack_line(item: PlanChangelogItem) -> str:
    name = _slack_code(item.name)
    if item.previous_name is not None:
        name = f"{_slack_code(item.previous_name)} → {name}"
    where = f" in {_slack_code(item.parent)}" if item.parent else ""
    line = f"• {name}{where}"
    if item.details:
        line += ": " + "; ".join(_slack_text(detail) for detail in item.details)
    return line


def render_slack(
    items: Sequence[PlanChangelogItem],
    summary: dict[str, int],
    *,
    heading: str,
    link: str = "",
    max_chars: int = SLACK_MAX_CHARS,
    max_lines_per_section: int = SLACK_MAX_LINES_PER_SECTION,
) -> str:
    """A short Slack mrkdwn message: at most ``max_chars``, whole lines only.

    ``heading`` and ``link`` are already formatted for Slack by the caller (the
    link with ``format_alert_link``). Lines past a section's cap, or past the
    budget, are dropped and counted in a closing "…and N more changes" line.
    """
    head = [f"*{_slack_text(heading)}*"]
    counts = _counts_line(summary)
    if counts:
        head.append(_slack_text(counts))
    footer_tail = [link] if link else []
    reserve = sum(len(line) + 1 for line in footer_tail) + 40
    budget = max_chars - reserve - sum(len(line) + 1 for line in head)

    body: list[str] = []
    omitted = 0
    used = 0
    for kind, groups in _grouped(items):
        section_lines = [_slack_line(row) for _, rows in groups for row in rows]
        title = f"*{_SECTION_TITLES[kind]}*"
        kept: list[str] = []
        for line in section_lines:
            cost = len(line) + 1 + (len(title) + 2 if not kept else 0)
            if len(kept) >= max_lines_per_section or used + cost > budget:
                break
            if not kept:
                used += len(title) + 2
            kept.append(line)
            used += len(line) + 1
        omitted += len(section_lines) - len(kept)
        if kept:
            body += ["", title, *kept]
    lines = [*head, *body]
    if omitted:
        lines += ["", f"…and {omitted} more changes"]
    lines += footer_tail
    return "\n".join(lines)
