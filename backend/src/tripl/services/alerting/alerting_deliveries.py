"""Alert deliveries, inbox, and correlation-state management."""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

from fastapi import HTTPException
from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import noload

from tripl import cache
from tripl.alert_templates import has_baseline, percent_delta_or_none
from tripl.alert_timeline import item_covers_bucket, item_last_bucket
from tripl.core.bucketing import to_utc
from tripl.jobs.catalog import SEND_ALERT_DELIVERY
from tripl.jobs.queue import enqueue_in_tx
from tripl.models.alert_correlation_state import (
    REOPEN_REASON_MANUAL,
    REOPEN_REASON_MUTE_EXPIRED,
    AlertCorrelationState,
)
from tripl.models.alert_delivery import AlertDelivery, AlertDeliveryStatus
from tripl.models.alert_delivery_item import AlertDeliveryItem, trim_scope_name
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.alert_rule import AlertRule
from tripl.models.anomaly_scope_override import (
    RATCHETABLE_SCOPE_TYPES,
    AnomalyScopeOverride,
    ratchet_min_expected_count,
    ratchet_sigma_threshold,
)
from tripl.models.domain_enums import AlertInboxStatus, AnomalyDirection, MetricScopeType
from tripl.models.project_anomaly_settings import (
    DEFAULT_MIN_EXPECTED_COUNT,
    DEFAULT_SIGMA_THRESHOLD,
    ProjectAnomalySettings,
)
from tripl.models.scan_config import ScanConfig
from tripl.models.signal_triage import SignalTriage
from tripl.models.user import User
from tripl.schemas.alert_owner import AlertOwnerRef
from tripl.schemas.alerting import (
    AlertDeliveryDetailResponse,
    AlertDeliveryItemResponse,
    AlertDeliveryListResponse,
    AlertDeliveryResponse,
    AlertInboxActionRequest,
    AlertInboxActionResponse,
    AlertInboxBulkActionRequest,
    AlertInboxBulkActionResponse,
    AlertInboxGroupResponse,
    AlertInboxListResponse,
    AlertInboxRuleRef,
    AlertInboxStatusCounts,
)
from tripl.services.alerting import alert_owner_routing
from tripl.services.alerting.alerting_cursors import (
    decode_delivery_cursor,
    decode_inbox_cursor,
    encode_delivery_cursor,
    encode_inbox_cursor,
)
from tripl.services.alerting.alerting_delivered_verdicts import still_flagged_by_item
from tripl.services.alerting.send_queue import queue_pagerduty_resolves_async
from tripl.services.notifications import already_told
from tripl.services.projects.project_lookup import resolve_project as _get_project
from tripl.services.signals.signal_verdict_read import VERDICT_ACTIONS, status_agrees
from tripl.services.signals.signal_verdict_rows import delete_verdict_rows

logger = logging.getLogger(__name__)

INBOX_LOOKBACK_DAYS = 30
INBOX_MAX_SOURCE_ITEMS = 2000

#: Maximum silenced incidents kept in the list past ``INBOX_LOOKBACK_DAYS``, per status.
#: A silenced group gets no new deliveries, so it would leave the window while
#: ``dispatch._suppressed_correlation_group_ids`` still suppresses it. An
#: indefinite mute would then have no card to unmute it from. The budget is per
#: status because ``resolved`` and ``acknowledged`` groups accumulate and would
#: crowd out ``muted`` ones.
INBOX_MAX_SILENCED_RESCUES = 50

#: How many scope names one inbox card carries. The card names the first and
#: lists the rest on request; the scope search reads the rows, not this list,
#: so the cap cannot hide a match (see :class:`InboxFilters`). The frontend mirrors it as
#: ``INBOX_SCOPE_NAME_LIMIT`` in pages/alerting/inboxCardLabels.ts to say "8+".
INBOX_SCOPE_NAME_LIMIT = 8

_GROUP_NOT_FOUND = "Alert correlation group not found"

#: Sorts a state that was never acted on to the bottom of the rescue ranking.
_NEVER_ACTED = datetime.min.replace(tzinfo=UTC)

# One joined row behind an inbox group: the item that fired plus the delivery
# that carried it and the three names the card renders.
InboxGroupRow = tuple[
    AlertDeliveryItem, AlertDelivery, AlertDestination, AlertRule, ScanConfig | None
]

# Callers may read only column attributes of these five entities. The three
# ``noload`` collections read as empty without an error, and any other
# relationship is not loaded. For more data, add a column here or run a second
# query. A new ``lazy="selectin"`` collection on any of them needs a ``noload``
# here, or every inbox request loads that whole collection.
_INBOX_GROUP_SELECT: Select[
    AlertDeliveryItem, AlertDelivery, AlertDestination, AlertRule, ScanConfig | None
] = cast(
    Select[AlertDeliveryItem, AlertDelivery, AlertDestination, AlertRule, ScanConfig | None],
    select(AlertDeliveryItem, AlertDelivery, AlertDestination, AlertRule, ScanConfig)
    .options(
        noload(AlertDelivery.items),
        noload(AlertDestination.rules),
        noload(AlertRule.filters),
    )
    .join(AlertDelivery, AlertDelivery.id == AlertDeliveryItem.delivery_id)
    .join(AlertDestination, AlertDestination.id == AlertDelivery.destination_id)
    .join(AlertRule, AlertRule.id == AlertDelivery.rule_id)
    .outerjoin(ScanConfig, ScanConfig.id == AlertDelivery.scan_config_id),
)

# Total order at the ``INBOX_MAX_SOURCE_ITEMS`` cap, shared by the inbox list
# and ``count_open_incidents``. ``AlertDelivery.id`` breaks same-timestamp
# ties across deliveries, and ``AlertDeliveryItem.id`` makes the cut
# deterministic inside multi-item deliveries.
_INBOX_SOURCE_ORDER = (
    AlertDelivery.created_at.desc(),
    AlertDelivery.id.desc(),
    AlertDeliveryItem.id.desc(),
)


def delivery_to_response(
    delivery: AlertDelivery,
    *,
    destination_name: str,
    rule_name: str,
    scan_name: str | None,
) -> AlertDeliveryResponse:
    is_local = delivery.channel == AlertDestinationType.demo_sink
    return AlertDeliveryResponse(
        id=delivery.id,
        project_id=delivery.project_id,
        scan_config_id=delivery.scan_config_id,
        scan_job_id=delivery.scan_job_id,
        destination_id=delivery.destination_id,
        rule_id=delivery.rule_id,
        destination_name=destination_name,
        rule_name=rule_name,
        scan_name=scan_name,
        status=delivery.status,
        channel=delivery.channel,
        matched_count=delivery.matched_count,
        payload_snapshot=delivery.payload_snapshot,
        error_message=delivery.error_message,
        is_local=is_local,
        is_simulated=is_local,
        created_at=delivery.created_at,
        updated_at=delivery.updated_at,
        sent_at=delivery.sent_at,
    )


async def list_deliveries(
    session: AsyncSession,
    slug: str,
    *,
    status: str | None = None,
    channel: str | None = None,
    destination_id: uuid.UUID | None = None,
    rule_id: uuid.UUID | None = None,
    scan_config_id: uuid.UUID | None = None,
    correlation_group_id: uuid.UUID | None = None,
    ungrouped: bool = False,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
    cursor: str | None = None,
) -> AlertDeliveryListResponse:
    project = await _get_project(session, slug)
    # Decoded before any query so a bad cursor is a 422 and costs nothing.
    after = decode_delivery_cursor(cursor) if cursor is not None else None

    filters = [AlertDelivery.project_id == project.id]
    if status is not None:
        filters.append(AlertDelivery.status == status)
    if channel is not None:
        filters.append(AlertDelivery.channel == channel)
    if destination_id is not None:
        filters.append(AlertDelivery.destination_id == destination_id)
    if rule_id is not None:
        filters.append(AlertDelivery.rule_id == rule_id)
    if scan_config_id is not None:
        filters.append(AlertDelivery.scan_config_id == scan_config_id)
    # Correlation group lives on ``AlertDeliveryItem`` (one delivery can carry
    # items from several incidents), so match deliveries with any item in the group.
    if correlation_group_id is not None:
        filters.append(
            AlertDelivery.id.in_(
                select(AlertDeliveryItem.delivery_id).where(
                    AlertDeliveryItem.correlation_group_id == correlation_group_id
                )
            )
        )
    # Every item written now carries an incident, so this selects
    # the older rows — invisible to the inbox and impossible to
    # acknowledge. Nesting alone would drop them silently and leave an audit trail
    # that looks complete and is not, so the page gives them their own section.
    if ungrouped:
        filters.append(
            ~AlertDelivery.id.in_(
                select(AlertDeliveryItem.delivery_id).where(
                    AlertDeliveryItem.correlation_group_id.is_not(None)
                )
            )
        )
    if date_from is not None:
        filters.append(AlertDelivery.created_at >= date_from)
    if date_to is not None:
        filters.append(AlertDelivery.created_at <= date_to)

    total = (
        await session.execute(select(func.count(AlertDelivery.id)).where(*filters))
    ).scalar_one()
    # Keyset continuation: strictly after the last row the reader holds
    # in (created_at DESC, id DESC) order. Applied to the page query only —
    # `total` stays the whole filtered set, which is what "of N" means.
    page_filters = list(filters)
    if after is not None:
        after_created, after_id = after
        page_filters.append(
            or_(
                AlertDelivery.created_at < after_created,
                and_(AlertDelivery.created_at == after_created, AlertDelivery.id < after_id),
            )
        )
    rows = (
        await session.execute(
            select(AlertDelivery, AlertDestination.name, AlertRule.name, ScanConfig.name)
            .join(AlertDestination, AlertDestination.id == AlertDelivery.destination_id)
            .join(AlertRule, AlertRule.id == AlertDelivery.rule_id)
            .outerjoin(ScanConfig, ScanConfig.id == AlertDelivery.scan_config_id)
            .where(*page_filters)
            # ``id`` breaks ``created_at`` ties from same-commit collections
            # and digests so page boundaries never repeat or skip a row.
            .order_by(AlertDelivery.created_at.desc(), AlertDelivery.id.desc())
            .offset(offset)
            # One row past the page answers "is there more?" without a second
            # count under the keyset filter.
            .limit(limit + 1)
        )
    ).all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    last_delivery = rows[-1][0] if rows else None

    return AlertDeliveryListResponse(
        items=[
            delivery_to_response(
                delivery,
                destination_name=destination_name,
                rule_name=rule_name,
                scan_name=scan_name,
            )
            for delivery, destination_name, rule_name, scan_name in rows
        ],
        total=total,
        next_cursor=(
            encode_delivery_cursor(last_delivery.created_at, last_delivery.id)
            if has_more and last_delivery is not None
            else None
        ),
    )


async def get_delivery(
    session: AsyncSession,
    slug: str,
    delivery_id: uuid.UUID,
) -> AlertDeliveryDetailResponse:
    project = await _get_project(session, slug)
    row = (
        await session.execute(
            select(AlertDelivery, AlertDestination.name, AlertRule.name, ScanConfig.name)
            .join(AlertDestination, AlertDestination.id == AlertDelivery.destination_id)
            .join(AlertRule, AlertRule.id == AlertDelivery.rule_id)
            .outerjoin(ScanConfig, ScanConfig.id == AlertDelivery.scan_config_id)
            .where(
                AlertDelivery.project_id == project.id,
                AlertDelivery.id == delivery_id,
            )
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Alert delivery not found")

    delivery, destination_name, rule_name, scan_name = row
    items = (
        (
            await session.execute(
                select(AlertDeliveryItem)
                .where(AlertDeliveryItem.delivery_id == delivery.id)
                .order_by(
                    AlertDeliveryItem.scope_type,
                    AlertDeliveryItem.bucket.desc(),
                )
            )
        )
        .scalars()
        .all()
    )

    # What the anomaly series says about each delivered bucket NOW, beside what
    # the delivery said then. A re-score can clear a delivered bucket, and the
    # incident page has to be able to say so rather than show the row next to
    # a point that is no longer marked.
    verdicts = await still_flagged_by_item(session, delivery.scan_config_id, items)
    item_responses = [
        AlertDeliveryItemResponse.model_validate(item).model_copy(
            update={"still_flagged": verdicts.get(item.id)}
        )
        for item in items
    ]

    told_ids = already_told.told_ids(items)
    owners_told: list[AlertOwnerRef] = []
    if told_ids:
        user_rows = (
            await session.execute(
                select(User.id, User.name, User.email).where(User.id.in_(told_ids))
            )
        ).all()
        owners_told = sorted(
            (
                AlertOwnerRef(
                    user_id=user_id,
                    name=alert_owner_routing.display_name(name, email or ""),
                )
                for user_id, name, email in user_rows
            ),
            key=lambda ref: (ref.name.lower(), ref.name, str(ref.user_id)),
        )

    return AlertDeliveryDetailResponse(
        **delivery_to_response(
            delivery,
            destination_name=destination_name,
            rule_name=rule_name,
            scan_name=scan_name,
        ).model_dump(),
        items=item_responses,
        owners_told=owners_told,
    )


async def retry_delivery(
    session: AsyncSession,
    slug: str,
    delivery_id: uuid.UUID,
) -> AlertDeliveryDetailResponse:
    """Reset a failed delivery to ``pending`` and re-enqueue ``send_alert_delivery``.

    Returns 409 unless status is ``failed`` and the destination is enabled.
    Clears ``error_message``, ``sent_at``, ``dispatch_attempts``, and
    ``claimed_at`` so the send task gets a fresh retry budget.
    """
    project = await _get_project(session, slug)
    delivery = await session.scalar(
        select(AlertDelivery).where(
            AlertDelivery.project_id == project.id,
            AlertDelivery.id == delivery_id,
        )
    )
    if delivery is None:
        raise HTTPException(status_code=404, detail="Alert delivery not found")
    if delivery.status != AlertDeliveryStatus.failed.value:
        raise HTTPException(
            status_code=409,
            detail="Only failed deliveries can be retried",
        )
    destination = await session.get(AlertDestination, delivery.destination_id)
    if destination is None or not destination.enabled:
        raise HTTPException(
            status_code=409,
            detail="Alert destination is disabled; enable it before retrying",
        )

    delivery.status = AlertDeliveryStatus.pending.value
    delivery.error_message = None
    delivery.sent_at = None
    # A fresh budget, and a row the send task can claim at once.
    delivery.dispatch_attempts = 0
    delivery.claimed_at = None
    # No dedup key: the job that just failed this delivery may still count as
    # running, and would swallow this one. The claim keeps two jobs from sending.
    await enqueue_in_tx(session, SEND_ALERT_DELIVERY, str(delivery_id))
    await session.commit()

    return await get_delivery(session, slug, delivery_id)


def _effective_inbox_status(state: AlertCorrelationState | None, now: datetime) -> str:
    if state is None:
        return "open"
    if state.status == "muted" and state.muted_until is not None and state.muted_until <= now:
        return "open"
    return state.status


def _silenced_orphan_group_ids(
    states: Iterable[AlertCorrelationState],
    *,
    windowed_group_ids: set[uuid.UUID],
    now: datetime,
) -> list[uuid.UUID]:
    """Select silenced incidents outside ``windowed_group_ids``. Runs no queries.

    A lapsed mute reads as ``open`` and is left out. Keeps the most recently acted-on
    :data:`INBOX_MAX_SILENCED_RESCUES` per status. The group id breaks the ties a bulk
    action leaves in ``acted_at``, so the cap picks the same set on each request.
    """
    by_status: dict[str, list[AlertCorrelationState]] = {}
    for state in states:
        if state.correlation_group_id in windowed_group_ids:
            continue
        effective = _effective_inbox_status(state, now)
        if effective == "open":
            continue
        by_status.setdefault(effective, []).append(state)

    def rescue_rank(state: AlertCorrelationState) -> tuple[datetime, str]:
        # A NULL `acted_at` sorts last rather than raising. `note` is the one
        # action that deliberately does not stamp it, so a state can carry a
        # status without one — and a comparison against `None` would take the
        # whole list down instead of ranking that row low.
        acted_at = state.acted_at if state.acted_at is not None else _NEVER_ACTED
        return (acted_at, str(state.correlation_group_id))

    rescued: list[uuid.UUID] = []
    for candidates in by_status.values():
        candidates.sort(key=rescue_rank, reverse=True)
        rescued.extend(
            state.correlation_group_id for state in candidates[:INBOX_MAX_SILENCED_RESCUES]
        )
    return rescued


async def _load_unwindowed_group_rows(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    correlation_group_ids: list[uuid.UUID],
) -> dict[uuid.UUID, list[InboxGroupRow]]:
    """Load delivery rows for ``correlation_group_ids`` without the lookback window.

    Runs one query capped at ``INBOX_MAX_SOURCE_ITEMS`` per group via
    ``row_number()`` so one large incident cannot starve the others.
    """
    if not correlation_group_ids:
        return {}

    ranked = (
        select(
            AlertDeliveryItem.id.label("item_id"),
            func.row_number()
            .over(
                partition_by=AlertDeliveryItem.correlation_group_id,
                order_by=_INBOX_SOURCE_ORDER,
            )
            .label("row_number"),
        )
        .select_from(AlertDeliveryItem)
        .join(AlertDelivery, AlertDelivery.id == AlertDeliveryItem.delivery_id)
        .where(
            AlertDelivery.project_id == project_id,
            AlertDeliveryItem.correlation_group_id.in_(correlation_group_ids),
        )
        .subquery()
    )
    rows = (
        (
            await session.execute(
                _INBOX_GROUP_SELECT.join(ranked, ranked.c.item_id == AlertDeliveryItem.id)
                .where(ranked.c.row_number <= INBOX_MAX_SOURCE_ITEMS)
                .order_by(*_INBOX_SOURCE_ORDER)
            )
        )
        .tuples()
        .all()
    )

    grouped: dict[uuid.UUID, list[InboxGroupRow]] = {}
    for row in rows:
        group_id = row[0].correlation_group_id
        if group_id is None:
            continue
        grouped.setdefault(group_id, []).append(row)
    return grouped


async def _load_acting_user_names(
    session: AsyncSession, user_ids: set[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """Resolve display names for the users who acted on these incidents.

    ONE query for the whole page. Every card can carry an "already handled by X"
    line, so resolving the name per group would put a SELECT behind each row of
    the inbox.
    """
    if not user_ids:
        return {}
    rows = (await session.execute(select(User.id, User.name).where(User.id.in_(user_ids)))).all()
    # ``name`` is nullable on User; omit unnamed users rather than falling back
    # to email because every project member can read the inbox.
    return {user_id: name for user_id, name in rows if name is not None}


def _acting_user_ids(states: Iterable[AlertCorrelationState | None]) -> set[uuid.UUID]:
    return {state.acted_by for state in states if state is not None and state.acted_by is not None}


def _acted_by_name(state: AlertCorrelationState | None, names: dict[uuid.UUID, str]) -> str | None:
    if state is None or state.acted_by is None:
        return None
    # A deleted user leaves acted_by NULLed by the FK, but a name can still be
    # missing if the row was written by a user this query did not resolve; the
    # card falls back to "handled" without a name rather than inventing one.
    return names.get(state.acted_by)


def _loudness_order(item: AlertDeliveryItem) -> tuple[bool, float]:
    """Ascending sort key placing the loudest item first.

    No-baseline items (``not has_baseline``) rank ahead of baselined ones by
    ``-abs(absolute_delta)``; baselined items rank by ``-abs(percent_delta)``.
    """
    if has_baseline(item.expected_count):
        return (True, -abs(item.percent_delta))
    return (False, -abs(item.absolute_delta))


def headline_item(items: Collection[AlertDeliveryItem]) -> AlertDeliveryItem:
    """Select the single item supplying an incident's title, link, counts, and owners.

    Picks newest by :func:`item_last_bucket` (span end on digest lines, not
    peak), breaking ties by :func:`_loudness_order`, ``scope_name``, and
    ``scope_ref`` so card title and metrics always come from the same item.
    """
    newest = max(item_last_bucket(item) for item in items)
    return min(
        (item for item in items if item_last_bucket(item) == newest),
        key=lambda item: (_loudness_order(item), item.scope_name, item.scope_ref),
    )


async def load_incident_items(
    session: AsyncSession, *, project_id: uuid.UUID, correlation_group_id: uuid.UUID
) -> list[tuple[AlertDeliveryItem, uuid.UUID | None]]:
    """One incident's items with their scan ids: the rows its own card is built from."""
    rows = await _load_unwindowed_group_rows(
        session, project_id=project_id, correlation_group_ids=[correlation_group_id]
    )
    return [
        (item, delivery.scan_config_id) for item, delivery, *_ in rows.get(correlation_group_id, [])
    ]


def _ordered_scope_names(rows: list[InboxGroupRow], headline: AlertDeliveryItem) -> list[str]:
    """Order distinct scope names with ``headline.scope_name`` first, then loudest.

    Determines the card title and which names survive ``INBOX_SCOPE_NAME_LIMIT``;
    alphabetical order breaks remaining ties.
    """
    loudest: dict[str, tuple[bool, float]] = {}
    for row in rows:
        item = row[0]
        order = _loudness_order(item)
        if item.scope_name not in loudest or order < loudest[item.scope_name]:
            loudest[item.scope_name] = order
    return sorted(loudest, key=lambda name: (name != headline.scope_name, loudest[name], name))


def _build_inbox_group_response(
    *,
    correlation_group_id: uuid.UUID,
    state: AlertCorrelationState | None,
    rows: list[InboxGroupRow],
    now: datetime,
    acted_by_name: str | None,
) -> AlertInboxGroupResponse:
    latest_item = headline_item([row[0] for row in rows])
    latest_delivery = max(rows, key=lambda row: row[1].created_at)[1]
    first_delivery_at = min(row[1].created_at for row in rows)
    scope_names = _ordered_scope_names(rows, latest_item)
    destination_names = sorted({row[2].name for row in rows})
    rules = sorted(
        {(row[3].id, row[3].name) for row in rows},
        # By NAME, with the id as the tie-break: two rules of one group can share
        # a name, and the pair has to have a stable order across requests.
        key=lambda rule: (rule[1], str(rule[0])),
    )
    rule_names = sorted({row[3].name for row in rows})
    scan_names = sorted({row[4].name for row in rows if row[4] is not None})
    delivery_ids = {row[1].id for row in rows}
    status = _effective_inbox_status(state, now)
    reopened_at = state.reopened_at if state is not None else None
    reopen_reason = state.reopen_reason if state is not None else None
    if status == "open" and state is not None and state.status == "muted":
        # A lapsed mute reads as open before any worker flipped the row: say so.
        reopened_at = state.muted_until
        reopen_reason = REOPEN_REASON_MUTE_EXPIRED
    elif status != "open":
        # Only an open incident has a reopen to explain.
        reopened_at = None
        reopen_reason = None
    # Uses ``has_baseline`` (not ``> 0``) so zero-baseline 0.0 placeholders are
    # excluded while negative-baseline catalog metrics still populate
    # ``max_abs_percent_delta``.
    baselined_deltas = [
        abs(row[0].percent_delta) for row in rows if has_baseline(row[0].expected_count)
    ]
    return AlertInboxGroupResponse(
        correlation_group_id=correlation_group_id,
        status=status,
        # Effective flag, so this payload reads like AlertRuleResponse's.
        muted=status == "muted",
        # Only while the mute is in force. A lapsed mute reads as ``open``, and the
        # raw column would put a past "muted until" date beside that badge.
        muted_until=state.muted_until if state is not None and status == "muted" else None,
        note=state.note if state else None,
        false_positive_count=state.false_positive_count if state else 0,
        item_count=len(rows),
        delivery_count=len(delivery_ids),
        # When the incident was last seen: a digest line's span end, not its
        # peak (``item_last_bucket``).
        latest_bucket=item_last_bucket(latest_item),
        latest_delivery_at=latest_delivery.created_at,
        first_delivery_at=first_delivery_at,
        direction=latest_item.direction,
        # Size of the newest firing as it was delivered, from rows already in
        # hand — no extra query. On a digest line that is its PEAK reading, the
        # numbers the line itself quoted.
        actual_count=latest_item.actual_count,
        expected_count=latest_item.expected_count,
        # Through the shared helper, never off the column: the stored 0.0 at a
        # zero baseline is a PLACEHOLDER and nothing may emit it
        # (see worker/tasks/metrics/dispatch.py).
        percent_delta=percent_delta_or_none(latest_item.percent_delta, latest_item.expected_count),
        max_abs_percent_delta=max(baselined_deltas) if baselined_deltas else None,
        # Routable identity of the newest item, so the incident card can offer
        # "go look at it" without expanding its deliveries first.
        scope_type=latest_item.scope_type,
        scope_ref=latest_item.scope_ref,
        event_id=latest_item.event_id,
        scope_types=sorted({row[0].scope_type for row in rows}),
        scope_names=scope_names[:INBOX_SCOPE_NAME_LIMIT],
        destination_names=destination_names,
        rule_names=rule_names,
        rules=[AlertInboxRuleRef(id=rule_id, name=name) for rule_id, name in rules],
        scan_names=scan_names,
        acted_at=state.acted_at if state else None,
        acted_by=state.acted_by if state else None,
        acted_by_name=acted_by_name,
        reopened_at=reopened_at,
        reopen_reason=reopen_reason,
    )


async def _with_owners(
    session: AsyncSession,
    project_id: uuid.UUID,
    page: list[AlertInboxGroupResponse],
    rows_by_group: dict[uuid.UUID, list[InboxGroupRow]],
) -> list[AlertInboxGroupResponse]:
    """Attach resolved owners to the served page of inbox cards in one bulk lookup.

    Owners come from each group's :func:`headline_item`, so every card shows
    the owners of the same scope it titles and links to.
    """
    if not page:
        return page
    headline_items = [
        headline_item([row[0] for row in rows_by_group[group.correlation_group_id]])
        for group in page
    ]
    owners = await alert_owner_routing.owner_refs_for(session, project_id, headline_items)
    return [
        group.model_copy(update={"owners": refs}) for group, refs in zip(page, owners, strict=True)
    ]


async def _render_inbox_groups(
    session: AsyncSession,
    rows_by_group: dict[uuid.UUID, list[InboxGroupRow]],
    states: dict[uuid.UUID, AlertCorrelationState],
    now: datetime,
) -> list[AlertInboxGroupResponse]:
    """One card per incident, in the order of ``rows_by_group``, owners left out."""
    names = await _load_acting_user_names(
        session, _acting_user_ids(states.get(group_id) for group_id in rows_by_group)
    )
    return [
        _build_inbox_group_response(
            correlation_group_id=group_id,
            state=states.get(group_id),
            rows=rows,
            now=now,
            acted_by_name=_acted_by_name(states.get(group_id), names),
        )
        for group_id, rows in rows_by_group.items()
    ]


def _inbox_sort_key(group: AlertInboxGroupResponse) -> tuple[bool, datetime, str]:
    """Descending sort key: effective ``open`` first, then activity, then group id.

    Keeping effective openness primary stops handled or muted incidents from
    pushing untouched open work off page 1 and restores lapsed mutes to the top.
    Tie-breaking on ``correlation_group_id`` keeps keyset pagination stable.
    """
    activity = group.latest_delivery_at
    if group.acted_at is not None:
        activity = max(activity, group.acted_at)
    return (group.status == AlertInboxStatus.open, activity, str(group.correlation_group_id))


@dataclass(frozen=True)
class InboxSourceRows:
    """Windowed inbox source rows plus ``truncated_at`` when the item cap hit.

    ``truncated_at`` is ``None`` if all rows within ``INBOX_LOOKBACK_DAYS`` fit
    under ``INBOX_MAX_SOURCE_ITEMS``, else the oldest admitted delivery's
    ``created_at``.
    """

    rows: list[InboxGroupRow]
    truncated_at: datetime | None


async def _load_inbox_source_rows(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    cutoff: datetime,
) -> InboxSourceRows:
    """Load windowed, deterministically capped source rows for the inbox.

    Single source shared by the inbox list and post-action card rebuilds.
    Fetches ``INBOX_MAX_SOURCE_ITEMS + 1`` rows to detect cap truncation and
    reports the oldest admitted row's ``created_at`` as ``truncated_at``.
    """
    fetched = list(
        (
            await session.execute(
                _INBOX_GROUP_SELECT.where(
                    AlertDelivery.project_id == project_id,
                    AlertDeliveryItem.correlation_group_id.is_not(None),
                    AlertDelivery.created_at >= cutoff,
                )
                .order_by(*_INBOX_SOURCE_ORDER)
                .limit(INBOX_MAX_SOURCE_ITEMS + 1)
            )
        )
        .tuples()
        .all()
    )
    if len(fetched) <= INBOX_MAX_SOURCE_ITEMS:
        return InboxSourceRows(rows=fetched, truncated_at=None)
    rows = fetched[:INBOX_MAX_SOURCE_ITEMS]
    return InboxSourceRows(rows=rows, truncated_at=rows[-1][1].created_at)


def _inbox_cutoff(now: datetime) -> datetime:
    return now - timedelta(days=INBOX_LOOKBACK_DAYS)


async def count_open_incidents(
    session: AsyncSession,
    project_ids: list[uuid.UUID],
) -> dict[uuid.UUID, int]:
    """Count open inbox incidents per project in two queries for the sidebar badge.

    Mirrors :func:`list_alert_inbox` (``INBOX_LOOKBACK_DAYS``, per-project
    ``INBOX_MAX_SOURCE_ITEMS``, ``_INBOX_SOURCE_ORDER``, and
    :func:`_effective_inbox_status`). Omits parent joins (``destination_id``
    and ``rule_id`` are NOT NULL; ``scan_config_id`` is outer-joined).
    """
    if not project_ids:
        return {}

    now = datetime.now(UTC)
    cutoff = _inbox_cutoff(now)
    # PARTITION BY project, because the list applies the cap to ONE project at a
    # time: a single global LIMIT would let one noisy project spend the whole
    # budget and empty every other project's badge.
    ranked_items = (
        select(
            AlertDelivery.project_id.label("project_id"),
            AlertDeliveryItem.correlation_group_id.label("correlation_group_id"),
            func.row_number()
            .over(partition_by=AlertDelivery.project_id, order_by=_INBOX_SOURCE_ORDER)
            .label("row_number"),
        )
        .select_from(AlertDeliveryItem)
        .join(AlertDelivery, AlertDelivery.id == AlertDeliveryItem.delivery_id)
        .where(
            AlertDelivery.project_id.in_(project_ids),
            AlertDeliveryItem.correlation_group_id.is_not(None),
            AlertDelivery.created_at >= cutoff,
        )
        .subquery()
    )
    rows = (
        await session.execute(
            select(ranked_items.c.project_id, ranked_items.c.correlation_group_id)
            .where(ranked_items.c.row_number <= INBOX_MAX_SOURCE_ITEMS)
            .distinct()
        )
    ).all()

    groups_by_project: dict[uuid.UUID, set[uuid.UUID]] = {}
    for project_id, group_id in rows:
        if group_id is None:
            continue
        groups_by_project.setdefault(project_id, set()).add(group_id)
    if not groups_by_project:
        return {}

    states = {
        (state.project_id, state.correlation_group_id): state
        for state in (
            await session.execute(
                select(AlertCorrelationState).where(
                    AlertCorrelationState.project_id.in_(project_ids)
                )
            )
        ).scalars()
    }
    return {
        project_id: sum(
            1
            for group_id in group_ids
            if _effective_inbox_status(states.get((project_id, group_id)), now)
            == AlertInboxStatus.open
        )
        for project_id, group_ids in groups_by_project.items()
    }


@dataclass(frozen=True)
class InboxFilters:
    """Non-status filters applied after grouping into ``AlertInboxGroupResponse``.

    ``direction`` and ``last_fired_*`` match the card's newest item and
    ``latest_delivery_at``. ``scope`` searches raw ``rows`` lazily instead of
    ``group.scope_names`` so ``INBOX_SCOPE_NAME_LIMIT`` never hides a match.
    """

    last_fired_from: datetime | None = None
    last_fired_to: datetime | None = None
    scope_type: MetricScopeType | None = None
    direction: AnomalyDirection | None = None
    scope: str | None = None

    @property
    def needle(self) -> str:
        """The scope search, normalized. Empty when there is nothing to search
        for — which whitespace alone is, since a cleared box posts one."""
        return (self.scope or "").strip().casefold()

    @property
    def is_active(self) -> bool:
        """Return whether any filter field is set so unfiltered requests skip the loop."""
        return (
            self.last_fired_from is not None
            or self.last_fired_to is not None
            or self.scope_type is not None
            or self.direction is not None
            or bool(self.needle)
        )

    def matches(self, group: AlertInboxGroupResponse, *, rows: list[InboxGroupRow]) -> bool:
        """Return whether ``group`` matches every active filter.

        Evaluates cheap fields first and builds :func:`_scope_haystack` from
        ``rows`` lazily only when ``needle`` is non-empty.
        """
        # A bare ``?from=2026-09-01`` parses to a naive datetime.
        if self.last_fired_from is not None and group.latest_delivery_at < to_utc(
            self.last_fired_from
        ):
            return False
        if self.last_fired_to is not None and group.latest_delivery_at > to_utc(self.last_fired_to):
            return False
        # `scope_types` is the whole set the incident fired on, unlike
        # `scope_type`, which names only the newest item. An incident holding one
        # release regression among ten event firings IS a release-regression
        # incident to somebody filtering for them.
        if self.scope_type is not None and self.scope_type not in group.scope_types:
            return False
        if self.direction is not None and group.direction != self.direction:
            return False
        # Last, and only now, because this is the expensive one.
        needle = self.needle
        return not needle or needle in _scope_haystack(rows)


def _scope_haystack(rows: list[InboxGroupRow]) -> str:
    """Every scope name and ref an incident fired on, case-folded into one
    string. Built from the ROWS so the eight-name display cap cannot hide a
    match — see :class:`InboxFilters`."""
    parts: set[str] = set()
    for item, *_rest in rows:
        parts.add(item.scope_name or "")
        parts.add(item.scope_ref or "")
    return "\n".join(sorted(parts)).casefold()


async def list_alert_inbox(
    session: AsyncSession,
    slug: str,
    *,
    status: str | None = None,
    filters: InboxFilters | None = None,
    limit: int = 50,
    offset: int = 0,
    cursor: str | None = None,
) -> AlertInboxListResponse:
    project = await _get_project(session, slug)
    after = decode_inbox_cursor(cursor) if cursor is not None else None
    now = datetime.now(UTC)
    source = await _load_inbox_source_rows(
        session, project_id=project.id, cutoff=_inbox_cutoff(now)
    )
    states = {
        state.correlation_group_id: state
        for state in (
            await session.execute(
                select(AlertCorrelationState).where(AlertCorrelationState.project_id == project.id)
            )
        ).scalars()
    }
    groups: dict[uuid.UUID, list[InboxGroupRow]] = {}
    for item, delivery, destination, rule, scan in source.rows:
        if item.correlation_group_id is None:
            continue
        groups.setdefault(item.correlation_group_id, []).append(
            (item, delivery, destination, rule, scan)
        )

    # Rescue silenced orphans for every status before rendering and filtering
    # so they go through the same response build, filter, chip counts, sort,
    # and pagination. Per-status caps make each slice match a status-filtered
    # query, and loading their rows lets ``filters.matches`` inspect them.
    orphan_ids = _silenced_orphan_group_ids(
        states.values(),
        windowed_group_ids=set(groups),
        now=now,
    )
    if orphan_ids:
        rescued = await _load_unwindowed_group_rows(
            session, project_id=project.id, correlation_group_ids=orphan_ids
        )
        for group_id in orphan_ids:
            group_rows = rescued.get(group_id)
            if group_rows is None:
                # A suppressed state whose deliveries are gone entirely — the
                # delivery rows cascade on destination or rule deletion while the
                # state does not. There is nothing to render a card from, so it
                # cannot be shown; log it rather than fail the whole list, since
                # every other incident on the page is still answerable.
                logger.warning(
                    "inbox: correlation group %s is %s but has no deliveries to render",
                    group_id,
                    _effective_inbox_status(states.get(group_id), now),
                )
                continue
            groups[group_id] = group_rows

    responses = await _render_inbox_groups(session, groups, states, now)
    if filters is not None and filters.is_active:
        responses = [
            group
            for group in responses
            if filters.matches(group, rows=groups[group.correlation_group_id])
        ]
    # Counted after every other filter and before the status one, so each chip
    # says what picking it would list.
    status_counts = AlertInboxStatusCounts.model_validate(
        Counter(str(group.status) for group in responses)
    )
    if status is not None:
        responses = [group for group in responses if group.status == status]
    responses.sort(key=_inbox_sort_key, reverse=True)
    total = len(responses)
    # Keyset continuation. The list is sorted DESCENDING on the key, so
    # "after the cursor" is every group whose key is strictly smaller. A group
    # that sorted down past the seam since the previous page is therefore still
    # served; one that sorted UP is already above the reader and reaches them on
    # the next refetch of page 1.
    remaining = (
        [group for group in responses if _inbox_sort_key(group) < after]
        if after is not None
        else responses[offset:]
    )
    page = await _with_owners(session, project.id, remaining[:limit], groups)
    return AlertInboxListResponse(
        items=page,
        total=total,
        status_counts=status_counts,
        next_cursor=(
            encode_inbox_cursor(_inbox_sort_key(page[-1]))
            if page and len(remaining) > limit
            else None
        ),
        # Reported off the SOURCE load, not off `responses`: the status filter
        # and paging both shrink the list for reasons the reader asked for, and
        # only this one is a bound they did not.
        window_truncated_at=source.truncated_at,
    )


async def get_alert_inbox_group(
    session: AsyncSession,
    slug: str,
    correlation_group_id: uuid.UUID,
) -> AlertInboxGroupResponse:
    """Resolve one incident from its delivery history, whatever its age.

    Ignores ``INBOX_LOOKBACK_DAYS`` so that deep links in old alert messages still
    open. Counts can therefore exceed the list's. They cover at most the newest
    ``INBOX_MAX_SOURCE_ITEMS`` item rows. An incident with no delivery rows is a 404.
    """
    project = await _get_project(session, slug)
    groups = await _build_inbox_groups(
        session,
        project_id=project.id,
        correlation_group_ids=[correlation_group_id],
        now=datetime.now(UTC),
        windowed=False,
        with_owners=True,
    )
    if not groups:
        raise HTTPException(status_code=404, detail=_GROUP_NOT_FOUND)
    return groups[0]


async def _build_inbox_groups(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    correlation_group_ids: list[uuid.UUID],
    now: datetime,
    windowed: bool,
    with_owners: bool,
) -> list[AlertInboxGroupResponse]:
    """Build inbox cards for ``correlation_group_ids`` in caller order.

    An incident with no delivery rows is omitted, so the result can be shorter than the
    input. ``windowed=True`` reads the list's capped source, so cards match the list.
    An incident absent from that source is read without the window.
    """
    found: dict[uuid.UUID, list[InboxGroupRow]] = {}
    if windowed:
        wanted = set(correlation_group_ids)
        source = await _load_inbox_source_rows(
            session, project_id=project_id, cutoff=_inbox_cutoff(now)
        )
        for row in source.rows:
            group_id = row[0].correlation_group_id
            if group_id in wanted:
                found.setdefault(group_id, []).append(row)
    found |= await _load_unwindowed_group_rows(
        session,
        project_id=project_id,
        correlation_group_ids=[gid for gid in correlation_group_ids if gid not in found],
    )
    rows_by_group = {gid: found[gid] for gid in correlation_group_ids if gid in found}
    states = await _load_correlation_states(session, project_id, rows_by_group)
    groups = await _render_inbox_groups(session, rows_by_group, states, now)
    if with_owners:
        return await _with_owners(session, project_id, groups, rows_by_group)
    return groups


async def _load_correlation_states(
    session: AsyncSession, project_id: uuid.UUID, correlation_group_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, AlertCorrelationState]:
    rows = await session.scalars(
        select(AlertCorrelationState).where(
            AlertCorrelationState.project_id == project_id,
            AlertCorrelationState.correlation_group_id.in_(list(correlation_group_ids)),
        )
    )
    return {state.correlation_group_id: state for state in rows}


async def _states_for(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    correlation_group_ids: list[uuid.UUID],
    not_found: str = _GROUP_NOT_FOUND,
) -> dict[uuid.UUID, AlertCorrelationState]:
    """Load or create ``AlertCorrelationState`` rows for ``correlation_group_ids``.

    Validates every id appears on a delivery item in ``project_id`` (404ing the
    whole batch if any is missing) and inserts missing state rows with
    ``ON CONFLICT DO NOTHING`` before re-reading.
    """
    known = set(
        await session.scalars(
            select(AlertDeliveryItem.correlation_group_id)
            .join(AlertDelivery, AlertDelivery.id == AlertDeliveryItem.delivery_id)
            .where(
                AlertDelivery.project_id == project_id,
                AlertDeliveryItem.correlation_group_id.in_(correlation_group_ids),
            )
            .distinct()
        )
    )
    if known != set(correlation_group_ids):
        raise HTTPException(status_code=404, detail=not_found)

    states = await _load_correlation_states(session, project_id, correlation_group_ids)
    missing = [group_id for group_id in correlation_group_ids if group_id not in states]
    if not missing:
        return states
    insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else postgresql_insert
    await session.execute(
        insert(AlertCorrelationState)
        .values(
            [
                {
                    "id": uuid.uuid4(),
                    "project_id": project_id,
                    "correlation_group_id": group_id,
                    "status": AlertInboxStatus.open.value,
                }
                for group_id in missing
            ]
        )
        .on_conflict_do_nothing(index_elements=["project_id", "correlation_group_id"])
    )
    return await _load_correlation_states(session, project_id, correlation_group_ids)


async def _tune_false_positive_thresholds(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    correlation_group_id: uuid.UUID,
) -> int:
    """Tighten per-scope ``AnomalyScopeOverride`` rows for an incident's scopes.

    Keys on ``(scan_config_id, scope_type, scope_ref)`` with NULL
    ``scan_config_id`` for ``metric`` scopes. Returns overrides written (0 for
    non-ratchetable scopes); overrides persist until deleted in Detection settings.
    """
    rows = (
        await session.execute(
            select(
                AlertDelivery.scan_config_id,
                AlertDeliveryItem.scope_type,
                AlertDeliveryItem.scope_ref,
                AlertDeliveryItem.scope_name,
            )
            .join(AlertDelivery, AlertDelivery.id == AlertDeliveryItem.delivery_id)
            .where(
                AlertDelivery.project_id == project_id,
                AlertDeliveryItem.correlation_group_id == correlation_group_id,
            )
            .distinct()
            # ``scope_name`` is a display label carried along, not part of the
            # key, so one scope can still come back on several rows with
            # different labels; ordering makes which label wins deterministic
            # and the ``seen`` set below keeps it to ONE ratchet step per scope.
            .order_by(AlertDeliveryItem.scope_name)
        )
    ).all()

    return await tune_false_positive_scopes(
        session,
        project_id=project_id,
        scopes=[
            FalsePositiveScope(
                scan_config_id=scan_config_id,
                scope_type=str(scope_type),
                scope_ref=scope_ref,
                scope_name=scope_name,
            )
            for scan_config_id, scope_type, scope_ref, scope_name in rows
        ],
    )


@dataclass(frozen=True)
class FalsePositiveScope:
    """One scope a false-positive verdict tightens detection on."""

    scan_config_id: uuid.UUID | None
    scope_type: str
    scope_ref: str
    scope_name: str | None = None


async def tune_false_positive_scopes(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    scopes: Iterable[FalsePositiveScope],
) -> int:
    """Ratchet ``AnomalyScopeOverride`` one step per ratchetable scope (no commit).

    Shared by :func:`_tune_false_positive_thresholds` and
    ``signal_verdict_service.set_verdict``. Uses NULL ``scan_config_id`` for
    ``metric`` scopes, skips non-ratchetable scopes, and returns count written.
    """
    scopes = list(scopes)
    if not scopes:
        return 0
    settings = await session.scalar(
        select(ProjectAnomalySettings).where(ProjectAnomalySettings.project_id == project_id)
    )
    base_sigma = settings.sigma_threshold if settings is not None else DEFAULT_SIGMA_THRESHOLD
    base_count = settings.min_expected_count if settings is not None else DEFAULT_MIN_EXPECTED_COUNT

    seen: set[tuple[uuid.UUID | None, str, str]] = set()
    for scope in scopes:
        scan_config_id = scope.scan_config_id
        scope_type = str(scope.scope_type)
        scope_ref = scope.scope_ref
        scope_name = trim_scope_name(scope.scope_name) if scope.scope_name else None
        if scope_type not in RATCHETABLE_SCOPE_TYPES:
            # Schema/distribution/variable-value drift and release regressions
            # reach the inbox too, but nothing scores them with these two knobs,
            # so a ratchet on them would only have moved unrelated volume
            # scopes. The group is still marked a false positive.
            continue
        # ``metric`` scopes are project-global: the anomaly row carries a NULL
        # config, so the override must too, or detection would never find it.
        config_id = None if scope_type == MetricScopeType.metric.value else scan_config_id
        key = (config_id, scope_type, scope_ref)
        if key in seen:
            continue
        seen.add(key)

        override = await session.scalar(
            select(AnomalyScopeOverride).where(
                AnomalyScopeOverride.project_id == project_id,
                AnomalyScopeOverride.scan_config_id.is_(None)
                if config_id is None
                else AnomalyScopeOverride.scan_config_id == config_id,
                AnomalyScopeOverride.scope_type == scope_type,
                AnomalyScopeOverride.scope_ref == scope_ref,
            )
        )
        if override is None:
            override = AnomalyScopeOverride(
                project_id=project_id,
                scan_config_id=config_id,
                scope_type=scope_type,
                scope_ref=scope_ref,
                scope_name=scope_name or trim_scope_name(scope_ref),
                sigma_threshold=base_sigma,
                min_expected_count=base_count,
                false_positive_count=0,
            )
            session.add(override)
        # Repeat clicks compound off the scope's own current value, so the
        # second false positive on the same scope is a second step, not a reset.
        override.sigma_threshold = ratchet_sigma_threshold(override.sigma_threshold)
        override.min_expected_count = ratchet_min_expected_count(override.min_expected_count)
        override.false_positive_count = (override.false_positive_count or 0) + 1
        override.scope_name = scope_name or override.scope_name
    await session.flush()
    # ``seen`` holds exactly the scopes that got a ratchet step: one entry per
    # override created or updated, deduplicated the same way the loop is.
    return len(seen)


async def _apply_inbox_action_to_state(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    state: AlertCorrelationState,
    action: str,
    note: str | None,
    muted_until: datetime | None,
    user_id: uuid.UUID,
    now: datetime,
) -> int | None:
    """Apply one triage action to a loaded state row without committing.

    Takes ``now`` for uniform bulk ``acted_at`` stamps. Preserves ``state.note``
    when ``note is None``, skips ``acted_*`` on ``"note"``, and returns
    ``overrides_written`` (``int`` only for ``false_positive``, else ``None``).
    """
    # ``None`` means the action cannot tighten detection, which is every action but
    # ``false_positive``. Do not return 0 for them: a client reads 0 as "no scopes
    # tightened" and would report a detection decision nobody took.
    overrides_written: int | None = None
    if action == "acknowledge":
        state.status = "acknowledged"
        state.muted_until = None
    elif action == "resolve":
        state.status = "resolved"
        state.muted_until = None
        # A person closing the incident here closes the page too: PagerDuty
        # would otherwise keep paging about something tripl calls resolved.
        # Queued for AFTER the caller's commit, so a decision that rolls back
        # resolves nothing; a no-op unless this incident ever paged PagerDuty.
        await queue_pagerduty_resolves_async(session, project_id, [state.correlation_group_id])
    elif action == "mute":
        state.status = "muted"
        state.muted_until = muted_until
    elif action == "reopen":
        state.status = "open"
        state.muted_until = None
        # A person's reopen is recorded like the system's, so the card can say
        # which one moved the incident (``acted_at`` is this same instant).
        state.reopened_at = now
        state.reopen_reason = REOPEN_REASON_MANUAL
    elif action == "false_positive":
        state.status = "false_positive"
        state.muted_until = None
        state.false_positive_count = (state.false_positive_count or 0) + 1
        overrides_written = await _tune_false_positive_thresholds(
            session,
            project_id=project_id,
            # Off the STATE row, not a separate parameter: the two must name the
            # same incident, and threading the id alongside a row that already
            # carries it is how they would eventually disagree.
            correlation_group_id=state.correlation_group_id,
        )
    elif action == "note":
        # Documents the incident and changes NOTHING else — see the acted_at
        # stamp below.
        pass
    else:
        raise HTTPException(status_code=422, detail="Unsupported alert inbox action")

    # Only a supplied note replaces the stored one, so a later action sent without
    # a note does not erase it.
    if note is not None:
        state.note = note.strip() or None
    # Stamped only by an action that actually decided something. The card's
    # "already handled by X on <date>" line is derived from acted_at, so a
    # note-only save that stamped it would forge a decision nobody took and
    # destroy the signal that tells a re-fired incident from a fresh one.
    if action != "note":
        state.acted_at = now
        state.acted_by = user_id
    # NO COMMIT — see this function's docstring. The caller owns it, and the bulk
    # caller owns exactly one for the whole batch.
    return overrides_written


async def prune_disagreeing_signal_verdicts(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    correlation_group_ids: Iterable[uuid.UUID],
) -> int:
    """Delete ``SignalTriage`` verdicts that disagree with their incident's new status.

    Reads ignore such a row, but a later status move could make it agree again and bring
    the old verdict back. :func:`delete_verdict_rows` also removes its chart annotation.
    Flushes but does not commit: call it before the commit that saves the status.
    """
    group_ids = set(correlation_group_ids)
    if not group_ids:
        return 0
    # Pending state changes must be visible to the status lookup below.
    await session.flush()
    item_rows = (
        await session.execute(
            select(
                AlertDeliveryItem.scope_ref,
                AlertDeliveryItem.bucket,
                AlertDeliveryItem.span_from,
                AlertDeliveryItem.span_to,
            )
            .join(AlertDelivery, AlertDelivery.id == AlertDeliveryItem.delivery_id)
            .where(
                AlertDelivery.project_id == project_id,
                AlertDeliveryItem.correlation_group_id.in_(group_ids),
            )
        )
    ).all()
    # A digest incident's newest signal is at the span's end, not at the peak.
    moments = [
        moment
        for _, bucket, span_from, span_to in item_rows
        for moment in (bucket, span_from, span_to)
        if moment is not None
    ]
    if not moments:
        return 0
    candidates = list(
        (
            await session.execute(
                select(SignalTriage).where(
                    SignalTriage.project_id == project_id,
                    SignalTriage.action.in_(sorted(VERDICT_ACTIONS)),
                    SignalTriage.scope_ref.in_({row[0] for row in item_rows}),
                    SignalTriage.bucket >= min(moments),
                    SignalTriage.bucket <= max(moments),
                )
            )
        ).scalars()
    )
    keyed: list[tuple[SignalKey, SignalTriage]] = []
    for row in candidates:
        if row.bucket is None:
            continue
        scope = str(row.scope_type)
        row_scan = None if scope == MetricScopeType.metric.value else row.scan_config_id
        keyed.append(((row_scan, scope, row.scope_ref, row.bucket), row))
    if not keyed:
        return 0
    refs = {
        key: ref
        for key, ref in (
            await incident_refs_for_signals(session, project_id, {key for key, _ in keyed})
        ).items()
        if ref.correlation_group_id in group_ids
    }
    stale = [
        row
        for key, row in keyed
        if (ref := refs.get(key)) is not None and not status_agrees(ref.status, str(row.action))
    ]
    return await delete_verdict_rows(session, project_id, stale)


async def invalidate_inbox_caches() -> None:
    """Clear project-list caches that include the sidebar's open-signal badge."""
    await cache.delete_prefix(cache.prefix_projects())


async def _act_on_incidents(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    correlation_group_ids: list[uuid.UUID],
    data: AlertInboxActionRequest | AlertInboxBulkActionRequest,
    user_id: uuid.UUID,
    not_found: str,
    with_owners: bool,
) -> tuple[list[AlertInboxGroupResponse], int | None]:
    """Apply one decision to every incident, then rebuild their cards.

    Does not commit: the caller commits the change together with its audit rows,
    then calls :func:`invalidate_inbox_caches`.
    Returns the cards and the number of scope overrides written, which is
    ``None`` unless the action was ``false_positive`` (single incident only).
    """
    states = await _states_for(
        session,
        project_id=project_id,
        correlation_group_ids=correlation_group_ids,
        not_found=not_found,
    )
    now = datetime.now(UTC)
    overrides_written: int | None = None
    for group_id in correlation_group_ids:
        overrides_written = await _apply_inbox_action_to_state(
            session,
            project_id=project_id,
            state=states[group_id],
            action=data.action,
            note=data.note,
            muted_until=data.muted_until,
            user_id=user_id,
            now=now,
        )
    # A note moves nothing, so it leaves every signal verdict as it was.
    if data.action != "note":
        await prune_disagreeing_signal_verdicts(
            session, project_id=project_id, correlation_group_ids=correlation_group_ids
        )
    await session.flush()

    groups = await _build_inbox_groups(
        session,
        project_id=project_id,
        correlation_group_ids=correlation_group_ids,
        now=now,
        windowed=True,
        with_owners=with_owners,
    )
    return groups, overrides_written


async def apply_alert_inbox_action(
    session: AsyncSession,
    slug: str,
    correlation_group_id: uuid.UUID,
    data: AlertInboxActionRequest,
    user_id: uuid.UUID,
) -> AlertInboxActionResponse:
    """Apply one triage action to one incident. Does not commit, see :func:`_act_on_incidents`."""
    project = await _get_project(session, slug)
    groups, overrides_written = await _act_on_incidents(
        session,
        project_id=project.id,
        correlation_group_ids=[correlation_group_id],
        data=data,
        user_id=user_id,
        not_found=_GROUP_NOT_FOUND,
        with_owners=True,
    )
    if not groups:
        raise HTTPException(status_code=404, detail=_GROUP_NOT_FOUND)
    return AlertInboxActionResponse(group=groups[0], overrides_written=overrides_written)


async def apply_signal_verdict_to_incident(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    correlation_group_id: uuid.UUID,
    action: str,
    note: str | None,
    user_id: uuid.UUID,
) -> AlertCorrelationState:
    """Apply an inbox ``action`` to the incident backing a signal verdict.

    Keeps the incident as source of truth with the same transitions,
    false-positive tuning, and ``acted_*`` stamps as an inbox click. Does not
    commit so the caller commits both incident and signal verdict together.
    """
    states = await _states_for(
        session, project_id=project_id, correlation_group_ids=[correlation_group_id]
    )
    state = states[correlation_group_id]
    await _apply_inbox_action_to_state(
        session,
        project_id=project_id,
        state=state,
        action=action,
        note=note,
        muted_until=None,
        user_id=user_id,
        now=datetime.now(UTC),
    )
    return state


def dedupe_correlation_group_ids(correlation_group_ids: list[uuid.UUID]) -> list[uuid.UUID]:
    """Deduplicate correlation group ids while preserving request order.

    The service and the route both use it, so they act on the same incidents. In the
    route, a repeated id would write two audit rows for one decision.
    """
    return list(dict.fromkeys(correlation_group_ids))


async def apply_alert_inbox_bulk_action(
    session: AsyncSession,
    slug: str,
    data: AlertInboxBulkActionRequest,
    user_id: uuid.UUID,
) -> AlertInboxBulkActionResponse:
    """Copy one triage decision onto every selected incident atomically (all-or-nothing).

    404s the whole batch if any group id is unknown. ``false_positive`` is
    rejected by ``AlertInboxBulkActionRequest`` so ``overrides_written`` is
    always ``None``. Mints ``batch_id`` here so response and route audit rows match.
    Does not commit, see :func:`_act_on_incidents`.
    """
    project = await _get_project(session, slug)
    group_ids = dedupe_correlation_group_ids(data.correlation_group_ids)
    groups, overrides_written = await _act_on_incidents(
        session,
        project_id=project.id,
        correlation_group_ids=group_ids,
        data=data,
        user_id=user_id,
        not_found="One or more alert correlation groups were not found",
        with_owners=False,
    )
    # Deleted concurrently: the state change is already staged, so this is not a 404.
    for group_id in set(group_ids) - {group.correlation_group_id for group in groups}:
        logger.warning(
            "alert inbox bulk action: no delivery rows left to rebuild group %s in project %s",
            group_id,
            project.id,
        )
    return AlertInboxBulkActionResponse(
        groups=groups,
        # Minted HERE, not in the route, so the id the response advertises and the
        # id stamped into all N audit rows cannot drift apart: the route reads it
        # back off this response rather than generating a second one.
        batch_id=uuid.uuid4(),
        overrides_written=overrides_written,
    )


# (scan_config_id, scope_type, scope_ref, bucket) — a signal's identity as the
# Anomalies page holds it. ``scan_config_id`` is None for a catalog metric.
SignalKey = tuple[uuid.UUID | None, str, str, datetime]


@dataclass(frozen=True)
class SignalIncidentRef:
    correlation_group_id: uuid.UUID
    status: str
    # Who last decided the incident's status and when, plus its note. Shown when the
    # signal has no verdict row that counts. ``acted_*`` stay NULL until someone
    # decides the status: saving a note alone does not set them.
    acted_by: uuid.UUID | None = None
    acted_at: datetime | None = None
    note: str | None = None
    # When the signal was first delivered into this incident. A verdict row set
    # on the signal before then keeps winning while the incident is untouched
    # (``signal_verdict_read.record_prevails``).
    routed_at: datetime | None = None


async def incident_refs_for_signals(
    session: AsyncSession,
    project_id: uuid.UUID,
    keys: Iterable[SignalKey],
) -> dict[SignalKey, SignalIncidentRef]:
    """Map each routed signal key to its newest incident and effective status.

    An item claims a signal at its peak or anywhere in its span. ``metric`` signals
    match with a NULL ``scan_config_id``. A lapsed mute reads as ``open``. Keys without
    an item are absent.
    """
    wanted = {
        (scan_config_id, str(scope_type), scope_ref, to_utc(bucket))
        for scan_config_id, scope_type, scope_ref, bucket in keys
    }
    if not wanted:
        return {}
    buckets = [key[3] for key in wanted]
    low, high = min(buckets), max(buckets)
    rows = (
        await session.execute(
            select(
                AlertDelivery.scan_config_id,
                AlertDeliveryItem.scope_type,
                AlertDeliveryItem.scope_ref,
                AlertDeliveryItem.bucket,
                AlertDeliveryItem.span_from,
                AlertDeliveryItem.span_to,
                AlertDeliveryItem.correlation_group_id,
                AlertDelivery.created_at,
            )
            .join(AlertDelivery, AlertDelivery.id == AlertDeliveryItem.delivery_id)
            .where(
                AlertDelivery.project_id == project_id,
                # Keeps the scan off older history through
                # ``ix_alert_delivery_project_created``. A delivery is never older
                # than a bucket it reports, so no match is lost.
                AlertDelivery.created_at >= low,
                or_(
                    and_(AlertDeliveryItem.bucket >= low, AlertDeliveryItem.bucket <= high),
                    and_(AlertDeliveryItem.span_from <= high, AlertDeliveryItem.span_to >= low),
                ),
                AlertDeliveryItem.correlation_group_id.is_not(None),
            )
            .order_by(AlertDelivery.created_at.asc(), AlertDelivery.id.asc())
        )
    ).all()

    wanted_buckets: dict[tuple[uuid.UUID | None, str, str], list[datetime]] = {}
    for scan_config_id, scope_type, scope_ref, bucket in wanted:
        wanted_buckets.setdefault((scan_config_id, scope_type, scope_ref), []).append(bucket)

    group_by_key: dict[SignalKey, uuid.UUID] = {}
    routed_at_by_key: dict[SignalKey, datetime | None] = {}
    for row in rows:
        (
            scan_config_id,
            scope_type,
            scope_ref,
            bucket,
            span_from,
            span_to,
            group_id,
            delivered_at,
        ) = row
        if group_id is None:
            continue
        # A catalog-metric signal carries no scan, whatever the delivery row
        # was filed under; match it on scope and bucket alone.
        signal_scan = None if scope_type == MetricScopeType.metric.value else scan_config_id
        scope = (signal_scan, str(scope_type), scope_ref)
        for wanted_bucket in wanted_buckets.get(scope, ()):
            if not item_covers_bucket(bucket, span_from, span_to, wanted_bucket):
                continue
            key = (*scope, wanted_bucket)
            # Ascending order: the newest group wins, and the first delivery
            # into that group is when the signal was routed to it.
            if group_by_key.get(key) != group_id:
                routed_at_by_key[key] = delivered_at
            group_by_key[key] = group_id
    if not group_by_key:
        return {}

    states = await _load_correlation_states(session, project_id, set(group_by_key.values()))
    now = datetime.now(UTC)
    return {
        key: _incident_ref(group_id, states.get(group_id), now, routed_at_by_key.get(key))
        for key, group_id in group_by_key.items()
    }


def _incident_ref(
    group_id: uuid.UUID,
    state: AlertCorrelationState | None,
    now: datetime,
    routed_at: datetime | None = None,
) -> SignalIncidentRef:
    return SignalIncidentRef(
        routed_at=routed_at,
        correlation_group_id=group_id,
        status=_effective_inbox_status(state, now),
        acted_by=state.acted_by if state is not None else None,
        acted_at=state.acted_at if state is not None else None,
        note=state.note if state is not None else None,
    )
