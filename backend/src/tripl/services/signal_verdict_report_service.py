"""Verdict precision report: a summary per project and scope, and an export.

Reads the stored ``SignalTriage`` verdict rows (the same rows the Anomalies page
writes) and nothing else is written. Two views:

* ``verdict_summary``: verdict counts per kind over a rolling window of signal
  buckets, the detector's precision (``real_issue / (real_issue +
  false_positive)``) and the same per scope, worst first.
* ``list_labelled_signals``: one row per verdict with the signal it answers,
  keyset-paged, for calibrating the detector on labelled data.

Only verdict rows count. A verdict that exists only on an incident (a status set
in the inbox, with no row on the signal) is left out: counting it would need the
list of signals in the window, and that list is not stored. For the same reason
there is no "signals without a verdict" figure: ``MetricAnomaly`` holds the
detector's current state, not its history.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core.bucketing import to_utc
from tripl.models.domain_enums import MetricScopeType, SignalVerdict
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.signal_triage import SignalTriage
from tripl.schemas.event_metric import (
    LabelledSignalListResponse,
    LabelledSignalRow,
    SignalVerdictScopeSummary,
    SignalVerdictSummaryResponse,
    SignalVerdictTally,
)
from tripl.services import signal_triage_service
from tripl.services._alerting_cursors import decode_verdict_cursor, encode_verdict_cursor
from tripl.services._signal_verdict_read import VERDICT_ACTIONS
from tripl.services.project_lookup import resolve_project

ScopeId = tuple[str, str]

_PROJECT_TOTAL_NAME = "Project total"


def precision(real_issue: int, false_positive: int) -> float | None:
    """``real_issue / (real_issue + false_positive)``, ``None`` with no such verdict."""
    decided = real_issue + false_positive
    return None if decided == 0 else real_issue / decided


def _tally(counts: dict[str, int]) -> SignalVerdictTally:
    return SignalVerdictTally(
        expected=counts.get(SignalVerdict.expected.value, 0),
        tracking_bug=counts.get(SignalVerdict.tracking_bug.value, 0),
        false_positive=counts.get(SignalVerdict.false_positive.value, 0),
        real_issue=counts.get(SignalVerdict.real_issue.value, 0),
    )


def _uuid_or_none(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


async def scope_names(
    session: AsyncSession, project_id: uuid.UUID, scopes: Iterable[ScopeId]
) -> dict[ScopeId, str | None]:
    """A display name per ``(scope_type, scope_ref)``; ``None`` when it has none.

    One query per scope type. Refs are parsed to UUIDs in Python rather than
    joined in SQL: ``scope_ref`` is text and the ids are native UUIDs, and a
    cast behaves differently on PostgreSQL and SQLite. A ref that does not
    parse, or an object that was deleted, gives ``None``.
    """
    wanted = set(scopes)
    names: dict[ScopeId, str | None] = {scope: None for scope in wanted}
    sources = {
        MetricScopeType.event.value: (Event.id, Event.name, Event.project_id),
        MetricScopeType.event_type.value: (
            EventType.id,
            EventType.display_name,
            EventType.project_id,
        ),
        MetricScopeType.metric.value: (
            MetricDefinition.id,
            MetricDefinition.display_name,
            MetricDefinition.project_id,
        ),
    }
    for scope_type, (id_col, name_col, project_col) in sources.items():
        by_id: dict[uuid.UUID, list[str]] = defaultdict(list)
        for kind, ref in wanted:
            parsed = _uuid_or_none(ref) if kind == scope_type else None
            if parsed is not None:
                by_id[parsed].append(ref)
        if not by_id:
            continue
        rows = await session.execute(
            select(id_col, name_col).where(project_col == project_id, id_col.in_(list(by_id)))
        )
        for object_id, name in rows.all():
            for ref in by_id[object_id]:
                names[(scope_type, ref)] = name
    for kind, ref in wanted:
        if kind == MetricScopeType.project_total.value:
            names[(kind, ref)] = _PROJECT_TOTAL_NAME
    return names


async def verdict_summary(
    session: AsyncSession,
    slug: str,
    *,
    days: int = 30,
    scope_limit: int = 50,
    now: datetime | None = None,
) -> SignalVerdictSummaryResponse:
    project = await resolve_project(session, slug)
    until = to_utc(now) if now is not None else datetime.now(UTC)
    since = until - timedelta(days=days)
    rows = (
        await session.execute(
            select(
                SignalTriage.scan_config_id,
                SignalTriage.scope_type,
                SignalTriage.scope_ref,
                SignalTriage.action,
                func.count(SignalTriage.id),
            )
            .where(
                SignalTriage.project_id == project.id,
                SignalTriage.action.in_(sorted(VERDICT_ACTIONS)),
                SignalTriage.bucket >= since,
                SignalTriage.bucket <= until,
            )
            .group_by(
                SignalTriage.scan_config_id,
                SignalTriage.scope_type,
                SignalTriage.scope_ref,
                SignalTriage.action,
            )
        )
    ).all()

    per_scope: dict[signal_triage_service.ScopeKey, dict[str, int]] = defaultdict(
        lambda: defaultdict(int)
    )
    overall: dict[str, int] = defaultdict(int)
    for scan_config_id, scope_type, scope_ref, action, count in rows:
        key = signal_triage_service.scope_key(scan_config_id, str(scope_type), scope_ref)
        per_scope[key][str(action)] += count
        overall[str(action)] += count

    names = await scope_names(session, project.id, {(key[1], key[2]) for key in per_scope})
    scopes = [
        SignalVerdictScopeSummary(
            scan_config_id=key[0],
            scope_type=MetricScopeType(key[1]),
            scope_ref=key[2],
            scope_name=names.get((key[1], key[2])),
            total=sum(counts.values()),
            counts=(tally := _tally(counts)),
            precision=precision(tally.real_issue, tally.false_positive),
        )
        for key, counts in per_scope.items()
    ]
    # Worst first: most false positives, then the lowest precision (a scope with
    # none to judge it by comes after one that has), then the busiest.
    scopes.sort(
        key=lambda s: (
            -s.counts.false_positive,
            s.precision is None,
            s.precision if s.precision is not None else 0.0,
            -s.total,
            s.scope_type.value,
            s.scope_ref,
        )
    )
    counts = _tally(overall)
    return SignalVerdictSummaryResponse(
        since=since,
        until=until,
        days=days,
        total=sum(overall.values()),
        counts=counts,
        precision=precision(counts.real_issue, counts.false_positive),
        scopes=scopes[:scope_limit],
        scopes_total=len(scopes),
    )


async def _anomalies_for(
    session: AsyncSession, rows: Sequence[SignalTriage]
) -> dict[signal_triage_service.SignalKey, MetricAnomaly]:
    """The detector rows still stored for a page of verdicts, keyed like a signal."""
    if not rows:
        return {}
    buckets = [to_utc(row.bucket) for row in rows if row.bucket is not None]
    found = (
        await session.execute(
            select(MetricAnomaly).where(
                MetricAnomaly.scope_ref.in_({row.scope_ref for row in rows}),
                # The page's own buckets, not the whole span between its first
                # and last: a page can cover months of a busy scope.
                MetricAnomaly.bucket.in_(sorted(set(buckets))),
            )
        )
    ).scalars()
    return {
        signal_triage_service.signal_key(
            a.scan_config_id, str(a.scope_type), a.scope_ref, a.bucket
        ): a
        for a in found
    }


async def list_labelled_signals(
    session: AsyncSession,
    slug: str,
    *,
    time_from: datetime | None = None,
    time_to: datetime | None = None,
    verdicts: Sequence[SignalVerdict] | None = None,
    scope_type: MetricScopeType | None = None,
    limit: int = 50,
    cursor: str | None = None,
) -> LabelledSignalListResponse:
    project = await resolve_project(session, slug)
    # Decoded before any query so a bad cursor is a 422 and costs nothing.
    after = decode_verdict_cursor(cursor) if cursor is not None else None

    actions = sorted(VERDICT_ACTIONS)
    if verdicts:
        actions = sorted({str(v.value) for v in verdicts} & VERDICT_ACTIONS)
    filters = [
        SignalTriage.project_id == project.id,
        SignalTriage.action.in_(actions),
        SignalTriage.bucket.is_not(None),
    ]
    if time_from is not None:
        filters.append(SignalTriage.bucket >= to_utc(time_from))
    if time_to is not None:
        filters.append(SignalTriage.bucket <= to_utc(time_to))
    if scope_type is not None:
        filters.append(SignalTriage.scope_type == scope_type.value)

    total = (
        await session.execute(select(func.count(SignalTriage.id)).where(*filters))
    ).scalar_one()
    page_filters = list(filters)
    if after is not None:
        after_bucket, after_id = after
        page_filters.append(
            or_(
                SignalTriage.bucket > after_bucket,
                and_(SignalTriage.bucket == after_bucket, SignalTriage.id > after_id),
            )
        )
    fetched = list(
        (
            await session.execute(
                select(SignalTriage)
                .where(*page_filters)
                .order_by(SignalTriage.bucket.asc(), SignalTriage.id.asc())
                .limit(limit + 1)
            )
        ).scalars()
    )
    has_more = len(fetched) > limit
    page = fetched[:limit]

    names = await scope_names(session, project.id, {(r.scope_type, r.scope_ref) for r in page})
    anomalies = await _anomalies_for(session, page)
    items: list[LabelledSignalRow] = []
    for row in page:
        assert row.bucket is not None  # filtered above; a verdict row always has one
        key = signal_triage_service.signal_key(
            row.scan_config_id, str(row.scope_type), row.scope_ref, row.bucket
        )
        anomaly = anomalies.get(key)
        items.append(
            LabelledSignalRow(
                id=row.id,
                scan_config_id=key[0],
                scope_type=MetricScopeType(str(row.scope_type)),
                scope_ref=row.scope_ref,
                scope_name=names.get((str(row.scope_type), row.scope_ref)),
                bucket=to_utc(row.bucket),
                direction=anomaly.direction if anomaly is not None else None,
                actual_value=anomaly.actual_count if anomaly is not None else None,
                expected_value=anomaly.expected_count if anomaly is not None else None,
                z_score=anomaly.z_score if anomaly is not None else None,
                verdict=SignalVerdict(str(row.action)),
                expected_reason=row.expected_reason,
                decided_at=to_utc(row.updated_at or row.created_at),
            )
        )
    last = page[-1] if page else None
    return LabelledSignalListResponse(
        items=items,
        total=total,
        next_cursor=(
            encode_verdict_cursor(last.bucket, last.id)
            if has_more and last is not None and last.bucket is not None
            else None
        ),
    )
