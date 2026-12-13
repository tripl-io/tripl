"""Release notes: the scorecard as Markdown. Every user string is escaped."""

from __future__ import annotations

from tripl.schemas.release import ReleaseScorecardResponse, ScorecardEvent
from tripl.services.plan_changelog import escape_markdown

_STATUS_TEXT = {
    "not_seen": "not seen yet",
    "rolling_out": "rolling out",
    "live": "live",
    "prerelease": "prerelease build",
}
_VERDICT_TEXT = {
    "arrived": "arrived",
    "arrived_late": "arrived late",
    "too_early": "too early to tell",
    "missing": "missing",
    "not_in_scan": "not in scan",
    "unknown": "unknown",
}
# Order of the sections, worst first.
_SECTIONS = ("missing", "arrived_late", "too_early", "arrived", "not_in_scan", "unknown")


def _event_line(event: ScorecardEvent, response: ReleaseScorecardResponse) -> str:
    name = escape_markdown(event.name) if event.name else "(unnamed)"
    if event.event_type_name:
        name = f"{escape_markdown(event.event_type_name)} / {name}"
    line = f"- **{name}**"
    if event.deleted:
        return f"{line}: removed from the plan since the merge"
    scan_names = {s.scan_config_id: s.scan_name for s in response.scans}
    notes: list[str] = []
    for cell in event.cells:
        if cell.verdict == "arrived_late" and cell.first_version:
            notes.append(
                f"{escape_markdown(scan_names.get(cell.scan_config_id))} first seen in "
                f"{escape_markdown(cell.first_version)}"
            )
    if notes:
        line += f" ({'; '.join(notes)})"
    for location in event.in_code:
        line += f"\n  - in code at {escape_markdown(location.path)}:{location.line}"
    for signal in event.contract:
        line += f"\n  - since this release: {escape_markdown(signal.summary)}"
    return line


def render(response: ReleaseScorecardResponse, project_name: str) -> str:
    version = escape_markdown(response.version)
    out = [f"# Release {version}", ""]
    if project_name:
        out += [f"Project: {escape_markdown(project_name)}", ""]
    status = _STATUS_TEXT[response.status]
    if response.live_since is not None:
        status += f" since {response.live_since.isoformat()}"
    out += [f"Status: {status}", ""]
    for warning in response.warnings:
        out.append(f"> {escape_markdown(warning.message)}")
    if response.warnings:
        out.append("")
    if response.branches:
        out.append("Branches: " + ", ".join(escape_markdown(b.name) for b in response.branches))
        out.append("")
    totals = response.totals
    out += [
        f"{totals.events} events: {totals.arrived} arrived, {totals.arrived_late} arrived late, "
        f"{totals.too_early} too early, {totals.missing} missing, "
        f"{totals.breaks_contract} with contract findings since this release.",
        "",
    ]
    for verdict in _SECTIONS:
        group = [e for e in response.events if e.verdict == verdict and not e.deleted]
        if not group:
            continue
        out += [f"## {_VERDICT_TEXT[verdict].capitalize()}", ""]
        out += [_event_line(e, response) for e in group]
        out.append("")
    removed = [e for e in response.events if e.deleted]
    if removed:
        out += ["## Removed from the plan", ""]
        out += [_event_line(e, response) for e in removed]
        out.append("")
    return "\n".join(out).rstrip() + "\n"
