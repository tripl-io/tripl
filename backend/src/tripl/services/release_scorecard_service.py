"""Release scorecard: what a release shipped, read from stored Postgres data.

Nothing here queries the warehouse. A release is a version string; its scorecard
joins every open branch whose ``target_version`` is the same release (matched
with ``tripl.semver``, so ``6.21`` and ``6.21.0`` are one), and judges each event
those branches merged against the stored per-version counts of every scan that
records an app version.

Contract signals are open drift findings and failing code-check calls. Neither
is split by version, so they are reported "since this release went live", never
"caused by" it.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.check_run import CheckRun, CheckRunCall
from tripl.models.event import Event
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.plan_branch import BranchKind, BranchStatus, PlanBranch
from tripl.models.plan_revision import PlanRevision, PlanRevisionKind
from tripl.models.project import Project
from tripl.models.property_drift import PropertyDrift
from tripl.models.scan_config import ScanConfig
from tripl.models.schema_drift import SCHEMA_DRIFT_STATUS_OPEN, SchemaDrift
from tripl.models.variable_value_drift import VariableValueDrift
from tripl.schemas.release import (
    CodeLocation,
    ContractSignal,
    ReleaseList,
    ReleaseScanStatus,
    ReleaseScorecardResponse,
    ReleaseStatusName,
    ReleaseSummary,
    ScorecardBranch,
    ScorecardCell,
    ScorecardEvent,
    ScorecardTotals,
    ScorecardWarning,
)
from tripl.semver import order_versions
from tripl.services import release_scorecard_markdown
from tripl.services.metric_series_service import load_project_version_rows
from tripl.services.release_scorecard_model import (
    EventVerdict,
    ReleaseState,
    SeriesRows,
    event_verdict,
    matching_versions,
    release_state,
    tally,
    version_matches,
)
from tripl.services.version_activation import compile_prerelease_pattern

# SQLite caps bound parameters; chunk every IN list well below it.
_CHUNK = 500
_IN_CODE_MAX = 3
_SIGNALS_PER_KIND_MAX = 3
# Worst first: the verdict an event shows when its scans disagree.
_VERDICT_RANK: dict[str, int] = {
    "missing": 0,
    "arrived_late": 1,
    "too_early": 2,
    "arrived": 3,
    "not_in_scan": 4,
    "unknown": 5,
}
_STATUS_RANK: dict[str, int] = {"live": 0, "rolling_out": 1, "prerelease": 2, "not_seen": 3}


def _chunks[T](items: Sequence[T], size: int = _CHUNK) -> Iterable[Sequence[T]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


class _ScanView:
    """One scan with a version column, its series and its state for a target."""

    def __init__(self, config: ScanConfig, series: SeriesRows) -> None:
        self.config = config
        self.series = series

    def state(self, target: str) -> ReleaseState:
        return release_state(
            self.series,
            target,
            share_min=self.config.app_version_active_share_min,
            prerelease_pattern=compile_prerelease_pattern(
                self.config.app_version_prerelease_pattern
            ),
        )


async def _load_scans(session: AsyncSession, project_id: uuid.UUID) -> list[_ScanView]:
    """Every scan of the project that records an app version, with its version series."""
    configs = (
        await session.scalars(
            select(ScanConfig)
            .where(ScanConfig.project_id == project_id, ScanConfig.app_version_column.is_not(None))
            .order_by(ScanConfig.name, ScanConfig.id)
        )
    ).all()
    views: list[_ScanView] = []
    for config in configs:
        series = await load_project_version_rows(
            session,
            project_id=project_id,
            scan_config_id=config.id,
            time_from=None,
            time_to=None,
        )
        views.append(_ScanView(config, series))
    return views


def _recent_versions(scans: list[_ScanView], limit: int = 3) -> list[str]:
    found = {v for scan in scans for (v, is_other) in scan.series if not is_other}
    return order_versions(found, reverse=True)[:limit]


async def check_target_version_seen(
    session: AsyncSession, project_id: uuid.UUID, version: str
) -> tuple[bool, str | None]:
    """Whether any scan has stored data for ``version``, and a warning when none has."""
    scans = await _load_scans(session, project_id)
    if not scans:
        return (
            False,
            "No scan in this project records an app version, so this release cannot be checked.",
        )
    if any(scan.state(version).status != "not_seen" for scan in scans):
        return True, None
    recent = ", ".join(_recent_versions(scans))
    hint = f" Recent versions: {recent}." if recent else ""
    return False, f"No scan has seen version {version} yet.{hint}"


async def _target_branches(
    session: AsyncSession, project_id: uuid.UUID, version: str | None
) -> list[PlanBranch]:
    """Open working branches that declare a target version (all, or those matching)."""
    rows = (
        await session.scalars(
            select(PlanBranch)
            .where(
                PlanBranch.project_id == project_id,
                PlanBranch.kind == BranchKind.working.value,
                PlanBranch.status != BranchStatus.closed.value,
                PlanBranch.target_version.is_not(None),
            )
            .order_by(PlanBranch.created_at, PlanBranch.id)
        )
    ).all()
    if version is None:
        return list(rows)
    return [b for b in rows if b.target_version and version_matches(b.target_version, version)]


def _best_state(states: list[ReleaseState]) -> tuple[ReleaseStatusName, datetime | None]:
    if not states:
        return "not_seen", None
    best = min(states, key=lambda s: _STATUS_RANK[s.status])
    lives = [s.live_since for s in states if s.live_since is not None]
    return best.status, (min(lives) if lives else None)


async def list_releases(session: AsyncSession, project_id: uuid.UUID) -> ReleaseList:
    """Declared target versions, newest first; ``6.21`` and ``6.21.0`` are one release."""
    branches = await _target_branches(session, project_id, None)
    scans = await _load_scans(session, project_id)
    groups: list[tuple[str, list[PlanBranch]]] = []
    for branch in branches:
        value = (branch.target_version or "").strip()
        for label, members in groups:
            if version_matches(label, value):
                members.append(branch)
                break
        else:
            groups.append((value, [branch]))
    ordered = order_versions((label for label, _ in groups), reverse=True)
    by_label = dict(groups)
    items: list[ReleaseSummary] = []
    for label in ordered:
        members = by_label[label]
        status, live_since = _best_state([scan.state(label) for scan in scans])
        events = {eid for b in members for eid in (b.scope_event_ids or [])}
        items.append(
            ReleaseSummary(
                version=label,
                status=status,
                live_since=live_since,
                branch_count=len(members),
                event_count=len(events),
            )
        )
    return ReleaseList(items=items, total=len(items))


async def _load_events(session: AsyncSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, Event]:
    found: dict[uuid.UUID, Event] = {}
    for chunk in _chunks(ids):
        for event in (await session.scalars(select(Event).where(Event.id.in_(chunk)))).all():
            found[event.id] = event
    return found


async def _merge_snapshot_names(
    session: AsyncSession, branch_ids: list[uuid.UUID]
) -> dict[str, tuple[str | None, str]]:
    """Event id -> (event type name, name) from the merge snapshots, for deleted events."""
    names: dict[str, tuple[str | None, str]] = {}
    if not branch_ids:
        return names
    revisions = (
        await session.scalars(
            select(PlanRevision)
            .where(
                PlanRevision.branch_id.in_(branch_ids),
                PlanRevision.kind == PlanRevisionKind.merge.value,
            )
            .order_by(PlanRevision.created_at)
        )
    ).all()
    for revision in revisions:
        for event in (revision.payload or {}).get("events", []):
            if "id" in event and "name" in event:
                names[str(event["id"])] = (event.get("event_type_name"), str(event["name"]))
    return names


async def _event_counts(
    session: AsyncSession, scan: _ScanView, event_ids: list[uuid.UUID]
) -> dict[uuid.UUID, dict[str, float]]:
    """Stored count per event and version string for one scan (every bucket summed)."""
    out: dict[uuid.UUID, dict[str, float]] = {}
    column = scan.config.app_version_column
    for chunk in _chunks(event_ids):
        rows = await session.execute(
            select(
                EventMetricBreakdown.event_id,
                EventMetricBreakdown.breakdown_value,
                func.sum(EventMetricBreakdown.count),
            )
            .where(
                EventMetricBreakdown.scan_config_id == scan.config.id,
                EventMetricBreakdown.breakdown_column == column,
                EventMetricBreakdown.is_other.is_(False),
                EventMetricBreakdown.event_id.in_(chunk),
            )
            .group_by(EventMetricBreakdown.event_id, EventMetricBreakdown.breakdown_value)
        )
        for event_id, value, total in rows.all():
            if event_id is None:
                continue
            out.setdefault(event_id, {})[str(value)] = float(total or 0)
    return out


async def _contract_signals(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    events: dict[uuid.UUID, Event],
    since: datetime,
) -> dict[uuid.UUID, list[ContractSignal]]:
    """Open drift findings detected since go-live, and failing calls of current check runs."""
    signals: dict[uuid.UUID, list[ContractSignal]] = {}
    ids = list(events)
    for chunk in _chunks(ids):
        for drift in (
            await session.scalars(
                select(PropertyDrift).where(
                    PropertyDrift.event_id.in_(chunk),
                    PropertyDrift.status == SCHEMA_DRIFT_STATUS_OPEN,
                    PropertyDrift.detected_at >= since,
                )
            )
        ).all():
            if drift.event_id is not None:
                signals.setdefault(drift.event_id, []).append(
                    ContractSignal(
                        kind="property_drift",
                        summary=f"Property drift ({drift.kind})",
                        detected_at=drift.detected_at,
                    )
                )
        for value_drift in (
            await session.scalars(
                select(VariableValueDrift).where(
                    VariableValueDrift.event_id.in_(chunk),
                    VariableValueDrift.status == SCHEMA_DRIFT_STATUS_OPEN,
                    VariableValueDrift.detected_at >= since,
                )
            )
        ).all():
            signals.setdefault(value_drift.event_id, []).append(
                ContractSignal(
                    kind="value_drift",
                    summary="Unexpected property values",
                    detected_at=value_drift.detected_at,
                )
            )
    type_ids = list({e.event_type_id for e in events.values()})
    events_by_type: dict[uuid.UUID, list[uuid.UUID]] = {}
    for event in events.values():
        events_by_type.setdefault(event.event_type_id, []).append(event.id)
    for chunk in _chunks(type_ids):
        for schema_drift in (
            await session.scalars(
                select(SchemaDrift).where(
                    SchemaDrift.event_type_id.in_(chunk),
                    SchemaDrift.status == SCHEMA_DRIFT_STATUS_OPEN,
                    SchemaDrift.detected_at >= since,
                )
            )
        ).all():
            for event_id in events_by_type.get(schema_drift.event_type_id, []):
                signals.setdefault(event_id, []).append(
                    ContractSignal(
                        kind="schema_drift",
                        summary=f"Schema drift on field {schema_drift.field_name}",
                        detected_at=schema_drift.detected_at,
                    )
                )
    for chunk in _chunks(ids):
        for call in (
            await session.scalars(
                select(CheckRunCall)
                .join(CheckRun, CheckRun.id == CheckRunCall.run_id)
                .where(
                    CheckRun.project_id == project_id,
                    CheckRun.is_current.is_(True),
                    CheckRunCall.event_id.in_(chunk),
                    CheckRunCall.status == "error",
                )
                .order_by(CheckRunCall.path, CheckRunCall.line)
            )
        ).all():
            if call.event_id is not None:
                signals.setdefault(call.event_id, []).append(
                    ContractSignal(
                        kind="check_error",
                        summary=f"Code check error at {call.path}:{call.line}",
                    )
                )
    return {event_id: _cap_signals(items) for event_id, items in signals.items()}


def _cap_signals(items: list[ContractSignal]) -> list[ContractSignal]:
    seen: dict[str, int] = {}
    kept: list[ContractSignal] = []
    for item in items:
        seen[item.kind] = seen.get(item.kind, 0) + 1
        if seen[item.kind] <= _SIGNALS_PER_KIND_MAX:
            kept.append(item)
    return kept


async def _code_locations(
    session: AsyncSession, project_id: uuid.UUID, event_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[CodeLocation]]:
    """Up to ``_IN_CODE_MAX`` call sites per event in the current check runs."""
    out: dict[uuid.UUID, list[CodeLocation]] = {}
    for chunk in _chunks(event_ids):
        calls = await session.scalars(
            select(CheckRunCall)
            .join(CheckRun, CheckRun.id == CheckRunCall.run_id)
            .where(
                CheckRun.project_id == project_id,
                CheckRun.is_current.is_(True),
                CheckRunCall.event_id.in_(chunk),
            )
            .order_by(CheckRunCall.path, CheckRunCall.line)
        )
        for call in calls.all():
            if call.event_id is None:
                continue
            bucket = out.setdefault(call.event_id, [])
            if len(bucket) < _IN_CODE_MAX:
                bucket.append(CodeLocation(path=call.path, line=call.line, status=call.status))
    return out


async def build_scorecard(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    version: str | None = None,
    branch_id: uuid.UUID | None = None,
    markdown: bool = False,
) -> ReleaseScorecardResponse:
    """The scorecard of one release; ``branch_id`` narrows it to a single branch."""
    target = (version or "").strip()
    if branch_id is not None:
        branch = await session.get(PlanBranch, branch_id)
        if branch is None or branch.project_id != project_id:
            raise HTTPException(status_code=404, detail="Branch not found")
        if branch.status == BranchStatus.closed.value:
            raise HTTPException(status_code=404, detail="Branch is closed")
        if not target:
            target = (branch.target_version or "").strip()
        branches = (
            [branch]
            if branch.target_version and version_matches(branch.target_version, target)
            else []
        )
    else:
        branches = await _target_branches(session, project_id, target) if target else []
    if not target:
        raise HTTPException(status_code=422, detail="A version is required")

    warnings: list[ScorecardWarning] = []
    scans = await _load_scans(session, project_id)
    states = [(scan, scan.state(target)) for scan in scans]
    status, live_since = _best_state([s for _, s in states])

    if not scans:
        warnings.append(
            ScorecardWarning(
                code="no_version_scan",
                message=(
                    "No scan records an app version. "
                    "Set an app version column in the scan settings."
                ),
            )
        )
    elif status == "not_seen":
        recent = ", ".join(_recent_versions(scans))
        warnings.append(
            ScorecardWarning(
                code="never_seen",
                message=f"No scan has seen version {target} yet."
                + (f" Recent versions: {recent}." if recent else ""),
            )
        )
    if status == "prerelease":
        warnings.append(
            ScorecardWarning(
                code="prerelease",
                message="This is a prerelease build, so no event is judged missing.",
            )
        )
    if len(scans) == 1 and scans[0].config.platform_column:
        warnings.append(
            ScorecardWarning(
                code="platform_combined",
                message=(
                    "Results are for all platforms combined "
                    f"(column {scans[0].config.platform_column})."
                ),
            )
        )
    if not branches:
        warnings.append(
            ScorecardWarning(
                code="no_branch",
                message=f"No open branch declares version {target} as its target.",
            )
        )
    if any(b.status == BranchStatus.merged.value and b.scope_event_ids is None for b in branches):
        warnings.append(
            ScorecardWarning(
                code="scope_unknown",
                message=(
                    "The event list for a merged branch is unknown "
                    "(it merged before the list was saved)."
                ),
            )
        )

    owner_by_event: dict[uuid.UUID, uuid.UUID] = {}
    for branch in branches:
        for raw in branch.scope_event_ids or []:
            try:
                owner_by_event.setdefault(uuid.UUID(str(raw)), branch.id)
            except ValueError:
                continue
    event_ids = list(owner_by_event)
    events_by_id = await _load_events(session, event_ids)
    deleted_ids = [i for i in event_ids if i not in events_by_id]
    snapshot_names = (
        await _merge_snapshot_names(session, [owner_by_event[i] for i in deleted_ids])
        if deleted_ids
        else {}
    )
    live_ids = [i for i in event_ids if i in events_by_id]

    counts_by_scan = {
        scan.config.id: await _event_counts(session, scan, live_ids) for scan, _ in states
    }
    any_live = any(s.status == "live" for _, s in states)
    signals: dict[uuid.UUID, list[ContractSignal]] = {}
    if any_live and live_since is not None:
        signals = await _contract_signals(
            session,
            project_id=project_id,
            events={i: events_by_id[i] for i in live_ids},
            since=live_since,
        )

    scorecard_events: list[ScorecardEvent] = []
    for event_id in event_ids:
        event = events_by_id.get(event_id)
        if event is None:
            type_name, name = snapshot_names.get(str(event_id), (None, None))
            scorecard_events.append(
                ScorecardEvent(
                    event_id=event_id,
                    event_type_name=type_name,
                    name=name,
                    deleted=True,
                    branch_id=owner_by_event[event_id],
                    verdict="unknown",
                    cells=[],
                )
            )
            continue
        cells: list[ScorecardCell] = []
        for scan, state in states:
            verdict = event_verdict(
                state=state,
                target=target,
                counts_by_version=counts_by_scan[scan.config.id].get(event_id, {}),
                event_type_id=event.event_type_id,
                scan_event_type_id=scan.config.event_type_id,
            )
            cells.append(
                ScorecardCell(
                    scan_config_id=scan.config.id,
                    verdict=verdict.verdict,
                    target_count=verdict.target_count,
                    first_version=verdict.first_version,
                )
            )
        overall: EventVerdict = (
            min((c.verdict for c in cells), key=lambda v: _VERDICT_RANK[v]) if cells else "unknown"
        )
        scorecard_events.append(
            ScorecardEvent(
                event_id=event_id,
                event_type_name=event.event_type.name if event.event_type else None,
                name=event.name,
                deleted=False,
                branch_id=owner_by_event[event_id],
                verdict=overall,
                cells=cells,
                contract=signals.get(event_id, []),
            )
        )
    missing_ids = [e.event_id for e in scorecard_events if e.verdict == "missing"]
    if missing_ids:
        locations = await _code_locations(session, project_id, missing_ids)
        for item in scorecard_events:
            if item.verdict == "missing":
                item.in_code = locations.get(item.event_id, [])

    counted = [e for e in scorecard_events if not e.deleted]
    totals = ScorecardTotals(
        events=len(scorecard_events),
        breaks_contract=sum(1 for e in counted if e.contract),
        **tally(e.verdict for e in counted),
    )
    response = ReleaseScorecardResponse(
        version=target,
        status=status,
        live_since=live_since,
        scans=[
            ReleaseScanStatus(
                scan_config_id=scan.config.id,
                scan_name=scan.config.name,
                app_version_column=scan.config.app_version_column or "",
                platform_column=scan.config.platform_column,
                status=state.status,
                matched_versions=matching_versions(scan.series, target),
                first_seen_at=state.first_seen_at,
                live_since=state.live_since,
                latest_bucket=state.latest_bucket,
            )
            for scan, state in states
        ],
        branches=[
            ScorecardBranch(
                id=b.id,
                name=b.name,
                status=BranchStatus(b.status),
                merged_at=b.merged_at,
                scope_known=b.scope_event_ids is not None,
            )
            for b in branches
        ],
        events=scorecard_events,
        totals=totals,
        warnings=warnings,
    )
    if markdown:
        project_name = await session.scalar(select(Project.name).where(Project.id == project_id))
        response.markdown = release_scorecard_markdown.render(response, project_name or "")
    return response
