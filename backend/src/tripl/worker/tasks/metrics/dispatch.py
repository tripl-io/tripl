from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, ColumnExpressionArgument, case, func, or_, select, true
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from tripl.alert_confirmation import awaiting_confirmation
from tripl.alert_templates import has_baseline, percent_delta_of, scope_has_direction
from tripl.alerting_matching import (
    PROJECT_GLOBAL_SCOPE_TYPES,
    AlertMatchCandidate,
    is_project_global_scope,
    rule_matches_anomaly,
)
from tripl.core.analyzers.anomaly_detector import SCOPE_METRIC
from tripl.core.bucketing import optional_to_utc, to_utc
from tripl.core.id_chunks import chunked
from tripl.core.intervals import INTERVALS
from tripl.metric_monitoring import monitored_metric_criteria
from tripl.models.alert_correlation_state import (
    REOPEN_REASON_MUTE_EXPIRED,
    REOPEN_REASON_NEW_FIRING,
    AlertCorrelationState,
)
from tripl.models.alert_delivery import AlertDelivery, AlertDeliveryStatus
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_pending_item import AlertPendingItem
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_state import AlertRuleState
from tripl.models.domain_enums import AnomalyDirection, MetricKind
from tripl.models.metric_definition import MetricDefinition
from tripl.models.scan_config import ScanConfig
from tripl.services.alerting.candidates import (
    build_alert_scope_names,
    build_event_type_by_event_id,
    load_drift_candidates,
)
from tripl.services.alerting.guards import SILENCING_INBOX_STATUSES
from tripl.services.alerting.send_queue import queue_pagerduty_resolves
from tripl.services.settings import app_settings_service
from tripl.worker.tasks.metrics.alert_payload import (
    _build_attribution_lines,
    _build_delivery_snapshot,
    _load_enabled_alert_destinations,
)
from tripl.worker.tasks.metrics.lifecycle_alerts import _get_lifecycle_candidates
from tripl.worker.tasks.metrics.signals import (
    _get_active_metric_anomaly_candidates,
    _get_latest_active_anomalies,
    _get_source_freshness_candidates,
    live_candidate_rows,
)
from tripl.worker.tasks.metrics.urls import (
    _build_alert_audit_url,
    _get_org_slug,
    _get_project_slug,
)

# Pure rule/anomaly matchers live in tripl.alerting_matching so the in-UI
# simulator and the live pipeline use a single source of truth. Kept as an
# alias here because this module references it via the private name.
_rule_matches_anomaly = rule_matches_anomaly
_CORRELATION_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "tripl-alert-correlation")


def _bucket_is_newer(bucket: datetime, previous: datetime | None) -> bool:
    """Compare stored SQLite and PostgreSQL buckets as UTC instants."""
    if previous is None:
        return True
    return to_utc(bucket) > to_utc(previous)


def _latest_bucket(bucket: datetime, previous: datetime | None) -> datetime:
    """Keep the original timestamp representation when advancing state."""
    if previous is None or _bucket_is_newer(bucket, previous):
        return bucket
    return previous


def _cooldown_elapsed(
    last_notified_at: datetime | None,
    *,
    now: datetime,
    cooldown_minutes: int,
) -> bool:
    """Return whether ``cooldown_minutes`` have passed since ``last_notified_at``.

    Keyed on the last sent delivery (``alerts.py``), independent of open/close
    transitions. ``None`` means never notified and returns ``True``.
    """
    last = optional_to_utc(last_notified_at)
    if last is None:
        return True
    return now - last >= timedelta(minutes=cooldown_minutes)


# Non-UUID partition literal for project-global scopes in
# ``_correlation_group_id``, guaranteed disjoint from any ``scan_config_id``
# UUID and independent of config lifecycle. Do not hash ``project_id`` here:
# ``rule_id`` already implies the project and a UUID would overlap config IDs.
_PROJECT_GLOBAL_PARTITION = "project-global"


def _scope_partition_id(scope_type: str, *, config_id: uuid.UUID | None) -> uuid.UUID | None:
    """Return ``None`` for project-global scopes (``metric``, ``lifecycle``), else ``config_id``.

    ``AlertRuleState``, ``AlertPendingItem`` and ``_correlation_group_id`` must all use
    this value, so every pass in a project shares one state row, one cooldown and one
    inbox handle. ``alerting_deliveries`` repeats the rule in its own code, for ``metric`` only.
    """
    return None if is_project_global_scope(scope_type) else config_id


def _correlation_group_id(
    *,
    scan_config_id: uuid.UUID | None,
    rule_id: uuid.UUID,
    scope_type: str,
    scope_ref: str,
    direction: str,
) -> uuid.UUID:
    """Return a stable UUIDv5 handle for one incident: ``(partition, rule, scope, direction)``.

    Omits ``bucket`` so inbox decisions survive until ``_release_incident_decisions``;
    includes scope so suppression stays per-scope. Callers pass
    ``_scope_partition_id`` (``None`` hashes as ``_PROJECT_GLOBAL_PARTITION``).
    """
    partition = _PROJECT_GLOBAL_PARTITION if scan_config_id is None else str(scan_config_id)
    return uuid.uuid5(
        _CORRELATION_NAMESPACE,
        f"{partition}:{rule_id}:{scope_type}:{scope_ref}:{direction}",
    )


def _suppressed_correlation_group_ids(
    session: Session,
    *,
    project_id: uuid.UUID,
) -> set[uuid.UUID]:
    now = datetime.now(UTC)
    rows = session.execute(
        select(AlertCorrelationState).where(
            AlertCorrelationState.project_id == project_id,
            AlertCorrelationState.status.in_(SILENCING_INBOX_STATUSES),
        )
    ).scalars()
    suppressed: set[uuid.UUID] = set()
    for state in rows:
        muted_until = optional_to_utc(state.muted_until)
        if state.status == "muted" and muted_until is not None and muted_until <= now:
            state.status = "open"
            state.muted_until = None
            state.reopened_at = now
            state.reopen_reason = REOPEN_REASON_MUTE_EXPIRED
            continue
        suppressed.add(state.correlation_group_id)
    return suppressed


def _incident_delivery_pending(
    session: Session,
    *,
    project_id: uuid.UUID,
    correlation_group_id: uuid.UUID,
) -> bool:
    """Whether a not-yet-sent delivery already carries this incident."""
    return (
        session.execute(
            select(AlertDeliveryItem.id)
            .join(AlertDelivery, AlertDeliveryItem.delivery_id == AlertDelivery.id)
            .where(
                AlertDelivery.project_id == project_id,
                AlertDelivery.status == AlertDeliveryStatus.pending.value,
                AlertDeliveryItem.correlation_group_id == correlation_group_id,
            )
            .limit(1)
        ).first()
        is not None
    )


def _unsent_incident_should_resend(
    session: Session,
    *,
    project_id: uuid.UUID,
    bucket: datetime,
    last_anomaly_bucket: datetime | None,
    correlation_group_id: uuid.UUID,
) -> bool:
    """Gate resending an active state whose last send never landed (NULL ``last_notified_at``).

    Always sends on a newer bucket; suppresses resending the same bucket while a
    pending delivery for ``correlation_group_id`` is still queued.
    """
    return _bucket_is_newer(bucket, last_anomaly_bucket) or not _incident_delivery_pending(
        session,
        project_id=project_id,
        correlation_group_id=correlation_group_id,
    )


def _incident_fired_at(state: AlertRuleState, anomaly: AlertMatchCandidate) -> datetime:
    """Return ``min(opened_at, anomaly.bucket)`` as the firing start for decision release.

    Any inbox decision taken at or after either timestamp belongs to the current
    incident or reading and stays; only older decisions are released.
    """
    opened_at = optional_to_utc(state.opened_at) or datetime.now(UTC)
    return min(opened_at, to_utc(anomaly.bucket))


def _release_incident_decisions(
    session: Session,
    *,
    project_id: uuid.UUID,
    fired_at_by_group: Mapping[uuid.UUID, datetime],
) -> set[uuid.UUID]:
    """Reopen inbox decisions older than ``fired_at`` for each handle, preserving active mutes.

    Decisions with ``acted_at >= fired_at`` belong to the current firing and stay;
    handles are per-direction so opposite directions are unaffected. Timed
    (``muted_until > now``) and indefinite (``muted_until IS NULL``) mutes stay.
    """
    released: set[uuid.UUID] = set()
    if not fired_at_by_group:
        return released
    now = datetime.now(UTC)
    for state in session.execute(
        select(AlertCorrelationState).where(
            AlertCorrelationState.project_id == project_id,
            AlertCorrelationState.correlation_group_id.in_(list(fired_at_by_group)),
            AlertCorrelationState.status != "open",
        )
    ).scalars():
        fired_at = fired_at_by_group[state.correlation_group_id]
        acted_at = optional_to_utc(state.acted_at)
        if acted_at is not None and acted_at >= fired_at:
            continue
        muted_until = optional_to_utc(state.muted_until)
        if state.status == "muted" and (muted_until is None or muted_until > now):
            continue
        state.status = "open"
        state.muted_until = None
        state.reopened_at = now
        state.reopen_reason = REOPEN_REASON_NEW_FIRING
        released.add(state.correlation_group_id)
    return released


# Columns of ``uq_alert_correlation_state_project_group`` (must match model).
# Passed as columns rather than a constraint name because SQLite upserts do not
# support ``ON CONFLICT ON CONSTRAINT``; both columns are NOT NULL.
_CORRELATION_STATE_CONFLICT_KEYS = ("project_id", "correlation_group_id")


def _touch_correlation_state(
    session: Session,
    *,
    project_id: uuid.UUID,
    correlation_group_id: uuid.UUID,
    seen_at: datetime,
) -> None:
    """Ensure an incident's inbox row exists and advance its ``last_seen_at``.

    ``_claim_rule_state`` does not serialize this: rule state has no direction, the handle does.
    ``DO NOTHING`` keeps the operator's columns; ``begin_nested()`` would flush the caller's rows.
    Compared in Python: on NULL, ``GREATEST`` skips it but SQLite ``max()`` returns NULL.
    """
    dialect = session.bind.dialect.name if session.bind is not None else "postgresql"
    insert = sqlite_insert if dialect == "sqlite" else postgresql_insert
    claim = (
        insert(AlertCorrelationState)
        .values(
            # Spelled out for symmetry with this package's other Core inserts;
            # UUIDMixin's ``default=uuid.uuid4`` would render it anyway. The
            # timestamp columns are left out because theirs are SERVER defaults,
            # which a Core INSERT does not bypass — and so is ``status``, which
            # is passed anyway so this row's opening state is stated where it is
            # made rather than read out of the migration.
            id=uuid.uuid4(),
            project_id=project_id,
            correlation_group_id=correlation_group_id,
            status="open",
            last_seen_at=seen_at,
        )
        .on_conflict_do_nothing(index_elements=list(_CORRELATION_STATE_CONFLICT_KEYS))
    )
    # RETURNING yields the id only when the row was actually inserted — DO
    # NOTHING inserts nothing and returns nothing — so this answers "did THIS
    # statement open the incident" without inferring it from what a later read
    # happens to find.
    created = (
        session.execute(claim.returning(AlertCorrelationState.id)).scalar_one_or_none() is not None
    )
    if created:
        return
    # Second statement takes a fresh READ COMMITTED snapshot (after Postgres
    # waits for an uncommitted peer to commit/abort); skip if row vanished on
    # concurrent project deletion.
    state = session.execute(
        select(AlertCorrelationState).where(
            AlertCorrelationState.project_id == project_id,
            AlertCorrelationState.correlation_group_id == correlation_group_id,
        )
    ).scalar_one_or_none()
    if state is None:
        return
    if state.last_seen_at is None or state.last_seen_at < seen_at:
        state.last_seen_at = seen_at


# The four columns of ``uq_alert_rule_state_scope``, and the same key MINUS the
# config for the partial ``uq_alert_rule_state_metric_scope``. Spelled out
# because the claim below names them as conflict targets while the model names
# them as the constraint and the index — they have to stay the same two lists,
# exactly as ``_PENDING_ITEM_*_CONFLICT_KEYS`` do for the buffer one table over.
_RULE_STATE_CONFLICT_KEYS = ("rule_id", "scan_config_id", "scope_type", "scope_ref")
_RULE_STATE_METRIC_CONFLICT_KEYS = ("rule_id", "scope_type", "scope_ref")


def _claim_rule_state(
    session: Session,
    *,
    rule_id: uuid.UUID,
    scan_config_id: uuid.UUID | None,
    scope_type: str,
    scope_ref: str,
    now: datetime,
    bucket: datetime,
) -> tuple[AlertRuleState | None, bool]:
    """Open a scope's state row; ``created`` is the concurrency-safe send claim.

    Uses ``ON CONFLICT DO NOTHING RETURNING id`` (preserving existing cooldown clocks;
    NULL ``scan_config_id`` targets the partial unique index). Re-reads under READ
    COMMITTED; returns ``(None, False)`` if the rule's states were cleared concurrently.
    """
    dialect = session.bind.dialect.name if session.bind is not None else "postgresql"
    insert = sqlite_insert if dialect == "sqlite" else postgresql_insert
    statement = insert(AlertRuleState).values(
        # Spelled out for symmetry with this package's other Core inserts;
        # UUIDMixin's ``default=uuid.uuid4`` would render it anyway. The
        # timestamp columns are left out because theirs are SERVER defaults,
        # which a Core INSERT does not bypass.
        id=uuid.uuid4(),
        rule_id=rule_id,
        scan_config_id=scan_config_id,
        scope_type=scope_type,
        scope_ref=scope_ref,
        is_active=True,
        opened_at=now,
        closed_at=None,
        last_anomaly_bucket=bucket,
    )
    if scan_config_id is None:
        claim = statement.on_conflict_do_nothing(
            index_elements=list(_RULE_STATE_METRIC_CONFLICT_KEYS),
            index_where=AlertRuleState.scan_config_id.is_(None),
        )
    else:
        claim = statement.on_conflict_do_nothing(
            index_elements=list(_RULE_STATE_CONFLICT_KEYS),
        )
    # RETURNING yields the id only when the row was actually inserted — DO
    # NOTHING inserts nothing and returns nothing — so this is the claim itself
    # and not an inference from what the re-read finds.
    created = session.execute(claim.returning(AlertRuleState.id)).scalar_one_or_none() is not None
    state = session.execute(
        select(AlertRuleState).where(
            AlertRuleState.rule_id == rule_id,
            # Spelled as IS NULL rather than left to ``== None`` to render
            # itself, the same care ``_buffer_pending_items`` takes with its
            # fallback read: a silently wrong answer here is a state row the run
            # cannot see and a notification nobody gets.
            AlertRuleState.scan_config_id.is_(None)
            if scan_config_id is None
            else AlertRuleState.scan_config_id == scan_config_id,
            AlertRuleState.scope_type == scope_type,
            AlertRuleState.scope_ref == scope_ref,
        )
    ).scalar_one_or_none()
    return state, created


def _incident_fired_if_sending(
    session: Session,
    config: ScanConfig | None,
    rule: AlertRule,
    anomaly: AlertMatchCandidate,
    state: AlertRuleState | None,
    *,
    project_id: uuid.UUID,
    correlation_group_id: uuid.UUID,
    cooldown_applies: bool,
    now: datetime,
) -> datetime | None:
    """Advance one scope's rule state; when it is to be sent, say when its incident began.

    ``None`` means "do not send". The state is opened, reopened and moved to the
    newest bucket either way, so the scope reads as firing while a cooldown
    swallows the notification.
    """
    if state is None:
        # The INSERT is the send claim, not the caller's lookup: a peer pass can
        # open the same project-global state in between. The loser converges on
        # that row and stays quiet, which swallows nothing: a peer whose delivery
        # never lands leaves the NULL ``last_notified_at`` that re-sends below.
        # No row at all: the rule is being deleted.
        state, created = _claim_rule_state(
            session,
            rule_id=rule.id,
            scan_config_id=_scope_partition_id(
                anomaly.scope_type, config_id=config.id if config is not None else None
            ),
            scope_type=anomaly.scope_type,
            scope_ref=anomaly.scope_ref,
            now=now,
            bucket=anomaly.bucket,
        )
        if state is None:
            return None
        should_send = created
    elif not state.is_active:
        state.is_active = True
        state.opened_at = now
        state.closed_at = None
        # The cooldown gates a reopening too: a volume scope closes and re-enters
        # here on almost every anomaly, so this is the normal path to a send, and
        # an ungated one would make ``cooldown_minutes`` inert.
        should_send = not cooldown_applies or _cooldown_elapsed(
            state.last_notified_at, now=now, cooldown_minutes=rule.cooldown_minutes
        )
    elif state.last_notified_at is None:
        should_send = _unsent_incident_should_resend(
            session,
            project_id=project_id,
            bucket=anomaly.bucket,
            last_anomaly_bucket=state.last_anomaly_bucket,
            correlation_group_id=correlation_group_id,
        )
    else:
        should_send = _bucket_is_newer(anomaly.bucket, state.last_anomaly_bucket) and (
            not cooldown_applies
            or _cooldown_elapsed(
                state.last_notified_at, now=now, cooldown_minutes=rule.cooldown_minutes
            )
        )
    state.last_anomaly_bucket = _latest_bucket(anomaly.bucket, state.last_anomaly_bucket)
    return _incident_fired_at(state, anomaly) if should_send else None


def dispatch_candidates_for_rule(
    session: Session,
    config: ScanConfig | None,
    *,
    destination: AlertDestination,
    rule: AlertRule,
    matched: Iterable[AlertMatchCandidate],
    load_state: Callable[[tuple[str, str]], AlertRuleState | None],
    suppressed_group_ids: set[uuid.UUID],
    project_slug: str,
    scope_names: dict[tuple[str, str], str],
    scan_job_id: uuid.UUID | None,
    now: datetime,
) -> tuple[list[uuid.UUID], int]:
    """Send gate: deliver or buffer ``matched`` for one rule, returning ``(ids, buffered)``.

    Centralizes cooldown, mute, reopen, and inbox suppression; never closes
    states (only callers seeing every candidate know which scopes went quiet).
    Mutates ``suppressed_group_ids`` in place as new firings release decisions.
    """
    # A destination on a cadence holds its alerts in ``alert_pending_items`` until
    # the digest is minted, and the cadence is its rate limiter. Applying the
    # rule's cooldown as well would put two limiters of the same period in series:
    # the clock starts when a digest is SENT, just after the fire instant, so the
    # next day's collections fall seconds short and every other digest is empty.
    cooldown_applies = destination.delivery_schedule_cron is None
    project_id = destination.project_id
    config_id = config.id if config is not None else None

    to_send: list[AlertMatchCandidate] = []
    correlation_by_anomaly: dict[int, uuid.UUID] = {}
    fired_at_by_group: dict[uuid.UUID, datetime] = {}
    for anomaly in matched:
        # Every item gets a handle, a solitary one too: the inbox lists only items
        # that have one. It hashes the PARTITION the scope's rows store, not the
        # config collecting now, or each scan of a project would mint its own
        # handle for one project-global scope and an inbox ack would miss the rest.
        group_id = _correlation_group_id(
            scan_config_id=_scope_partition_id(anomaly.scope_type, config_id=config_id),
            rule_id=rule.id,
            scope_type=anomaly.scope_type,
            scope_ref=anomaly.scope_ref,
            direction=anomaly.direction,
        )
        fired_at = _incident_fired_if_sending(
            session,
            config,
            rule,
            anomaly,
            load_state((anomaly.scope_type, anomaly.scope_ref)),
            project_id=project_id,
            correlation_group_id=group_id,
            cooldown_applies=cooldown_applies,
            now=now,
        )
        if fired_at is not None:
            to_send.append(anomaly)
            correlation_by_anomaly[id(anomaly)] = group_id
            fired_at_by_group[group_id] = fired_at

    # A muted monitor delivers nothing, but the states above are updated first, so
    # it is not stuck "firing" on a stale scope once the mute lapses. NULL on an
    # AlertRule means NOT MUTED; ``_release_incident_decisions`` reads a NULL the
    # opposite way (the indefinite inbox mute), so do not unify the two checks.
    rule_muted_until = optional_to_utc(rule.muted_until)
    if not to_send or (rule_muted_until is not None and rule_muted_until > now):
        return [], 0

    # Past the mute, the firing is certain to be delivered or buffered, so only now
    # does it release an older inbox decision on its own handle. A flush that later
    # drops a buffered item leaves the reopen without a delivery; that is accepted.
    suppressed_group_ids -= _release_incident_decisions(
        session, project_id=project_id, fired_at_by_group=fired_at_by_group
    )
    to_send = [
        anomaly
        for anomaly in to_send
        if correlation_by_anomaly[id(anomaly)] not in suppressed_group_ids
    ]
    if not to_send:
        return [], 0

    if destination.delivery_schedule_cron is None:
        return (
            [
                _create_delivery(
                    session,
                    config,
                    project_slug=project_slug,
                    rule=rule,
                    destination=destination,
                    anomalies=to_send,
                    scope_names=scope_names,
                    correlation_by_anomaly=correlation_by_anomaly,
                    scan_job_id=scan_job_id,
                )
            ],
            0,
        )
    # Held for the next digest window. When the destination goes back to
    # "Immediately", ``alerting_destinations.update_destination`` splits these
    # rows by this gate: a scope with a NULL ``last_notified_at`` is re-sent by
    # the next collection, so its row is discarded; the others would not be, so
    # theirs stay for the flusher to drain.
    return [], _buffer_pending_items(
        session,
        config,
        rule=rule,
        destination=destination,
        anomalies=to_send,
        scope_names=scope_names,
        correlation_by_anomaly=correlation_by_anomaly,
        scan_job_id=scan_job_id,
        now=now,
    )


def _load_active_candidates(
    session: Session,
    config: ScanConfig,
    *,
    freshness_as_of: datetime | None,
) -> tuple[dict[tuple[str, str], AlertMatchCandidate], set[uuid.UUID]]:
    """Every scope firing for this config, and the ids only a confirming rule may see."""
    confirmation_only: set[uuid.UUID] = set()
    candidates: dict[tuple[str, str], AlertMatchCandidate] = {}
    candidates.update(
        _get_latest_active_anomalies(session, config, confirmation_only=confirmation_only)
    )
    # Only ``event_composition`` metrics are dispatched by a scan run; ``fact`` and
    # ``sql`` metrics are dispatched by their own collection pass.
    candidates.update(
        _get_active_metric_anomaly_candidates(
            session,
            config.project_id,
            MetricDefinition.kind == MetricKind.event_composition,
            confirmation_only=confirmation_only,
        )
    )
    candidates.update(
        ((candidate.scope_type, candidate.scope_ref), candidate)
        for candidate in load_drift_candidates(session, live_candidate_rows(session, config))
    )
    # Source freshness: at most one candidate per scan config, gated by
    # ``include_source_freshness``.
    candidates.update(_get_source_freshness_candidates(session, config, freshness_as_of))
    # Lifecycle findings: project-global candidates gated by ``include_lifecycle``;
    # shared NULL partition ensures a multi-scan project alerts once per finding.
    candidates.update(_get_lifecycle_candidates(session, config))
    return candidates, confirmation_only


def _lock_project_global_states(
    session: Session,
    destinations: list[AlertDestination],
    *criteria: ColumnExpressionArgument[bool],
) -> defaultdict[uuid.UUID, list[AlertRuleState]]:
    """Lock and return enabled rules' project-global states by ``rule_id`` until commit.

    Serializes concurrent passes sharing project-global state; uses one
    consistently ordered statement across all rules to avoid lock deadlocks.
    """
    states: defaultdict[uuid.UUID, list[AlertRuleState]] = defaultdict(list)
    for state in session.execute(
        select(AlertRuleState)
        .where(
            AlertRuleState.rule_id.in_(
                [rule.id for dest in destinations for rule in dest.rules if rule.enabled]
            ),
            AlertRuleState.scan_config_id.is_(None),
            *criteria,
        )
        .order_by(AlertRuleState.rule_id, AlertRuleState.scope_type, AlertRuleState.scope_ref)
        .with_for_update()
    ).scalars():
        states[state.rule_id].append(state)
    return states


def _close_quiet_states(
    session: Session,
    config: ScanConfig | None,
    rule: AlertRule,
    states: Mapping[tuple[str, str], AlertRuleState],
    *,
    project_id: uuid.UUID,
    matched_keys: set[tuple[str, str]],
    now: datetime,
) -> None:
    """Close active states whose scope no longer matches and queue PagerDuty resolves.

    Queues resolves once on the close transition (offering both directions since
    ``AlertRuleState`` has no direction). Does not release inbox decisions.
    """
    config_id = config.id if config is not None else None
    just_closed: list[tuple[str, str]] = []
    for key, state in states.items():
        if state.is_active and key not in matched_keys:
            state.is_active = False
            state.closed_at = now
            just_closed.append(key)
    if just_closed:
        queue_pagerduty_resolves(
            session,
            project_id,
            [
                _correlation_group_id(
                    scan_config_id=_scope_partition_id(scope_type, config_id=config_id),
                    rule_id=rule.id,
                    scope_type=scope_type,
                    scope_ref=scope_ref,
                    direction=direction.value,
                )
                for scope_type, scope_ref in just_closed
                for direction in AnomalyDirection
            ],
        )


def _dispatch_candidates(
    session: Session,
    *,
    project_id: uuid.UUID,
    config: ScanConfig | None,
    destinations: list[AlertDestination],
    candidates: Mapping[tuple[str, str], AlertMatchCandidate],
    confirmation_only: set[uuid.UUID],
    global_states: Mapping[uuid.UUID, list[AlertRuleState]],
    scan_job_id: uuid.UUID | None,
) -> tuple[list[uuid.UUID], int]:
    """Run the destination/rule dispatch loop for one scan or metric-collection pass.

    When ``config`` is ``None`` (metric-collection pass), skips scan-owned states
    so only the locked project-global states in ``global_states`` are touched.
    """
    now = datetime.now(UTC)
    project_slug = _get_project_slug(session, project_id)
    scope_names = build_alert_scope_names(session, list(candidates.values()))
    # Event-anchored candidates store a NULL event_type_id on purpose; without
    # this map an ``event_type`` filter is silently inert for every one of them.
    event_type_by_event_id = build_event_type_by_event_id(session, candidates.values())
    delivery_ids: list[uuid.UUID] = []
    buffered_count = 0
    suppressed_group_ids = _suppressed_correlation_group_ids(
        session,
        project_id=project_id,
    )

    for destination in destinations:
        for rule in (rule for rule in destination.rules if rule.enabled):
            # Two disjoint partitions: this config's own states (when a scan
            # drives the pass), and the locked project-global states passed in.
            # A miss is not a race-safe existence check; ``_claim_rule_state``
            # settles that.
            existing_states: dict[tuple[str, str], AlertRuleState] = {}
            if config is not None:
                existing_states.update(
                    {
                        (state.scope_type, state.scope_ref): state
                        for state in session.execute(
                            select(AlertRuleState).where(
                                AlertRuleState.rule_id == rule.id,
                                AlertRuleState.scan_config_id == config.id,
                                AlertRuleState.scope_type.not_in(PROJECT_GLOBAL_SCOPE_TYPES),
                            )
                        ).scalars()
                    }
                )
            for state in global_states.get(rule.id, ()):
                existing_states[(state.scope_type, state.scope_ref)] = state

            matched = [
                candidate
                for candidate in candidates.values()
                if (rule.confirm_hourly_anomalies or candidate.id not in confirmation_only)
                and _rule_matches_anomaly(
                    rule, candidate, event_type_by_event_id=event_type_by_event_id
                )
            ]
            _close_quiet_states(
                session,
                config,
                rule,
                existing_states,
                project_id=project_id,
                matched_keys={(anomaly.scope_type, anomaly.scope_ref) for anomaly in matched},
                now=now,
            )
            ids, held = dispatch_candidates_for_rule(
                session,
                config,
                destination=destination,
                rule=rule,
                # An unconfirmed hour keeps an open incident alive (it is in
                # ``matched_keys``) but claims no send and starts no cooldown.
                matched=[
                    anomaly
                    for anomaly in matched
                    if not (rule.confirm_hourly_anomalies and awaiting_confirmation(anomaly))
                ],
                load_state=existing_states.get,
                suppressed_group_ids=suppressed_group_ids,
                project_slug=project_slug,
                scope_names=scope_names,
                scan_job_id=scan_job_id,
                now=now,
            )
            delivery_ids.extend(ids)
            buffered_count += held

    return delivery_ids, buffered_count


def _monitored_self_dispatched_metric_refs(session: Session, project_id: uuid.UUID) -> list[str]:
    """Scope refs of monitored fact/SQL metrics, whose collection owns their dispatch.

    Archived, unmonitored, and deleted metrics are excluded so the scan pass
    still sees their open states and closes them.
    """
    return [
        str(metric_id)
        for metric_id in session.scalars(
            select(MetricDefinition.id).where(
                MetricDefinition.project_id == project_id,
                *monitored_metric_criteria(),
                MetricDefinition.kind != MetricKind.event_composition,
            )
        )
    ]


def _prepare_alert_deliveries(
    session: Session,
    config: ScanConfig,
    *,
    scan_job_id: uuid.UUID | None,
    buffered: list[int] | None = None,
    freshness_as_of: datetime | None = None,
) -> list[uuid.UUID]:
    """Mint deliveries for immediate destinations and buffer items for scheduled ones.

    ``freshness_as_of`` aligns source-freshness alerts with the caller's hold
    clock (default now). ``buffered`` is an out-list receiving the buffered count
    so callers can distinguish buffered digests from zero matches.
    """
    destinations = _load_enabled_alert_destinations(session, config.project_id)
    if not destinations:
        return []

    active_candidates, confirmation_only = _load_active_candidates(
        session, config, freshness_as_of=freshness_as_of
    )
    # Exclude states of monitored fact/SQL metrics: their own collection pass
    # dispatches them, so leaving them here would close their live incidents.
    state_criteria: list[ColumnExpressionArgument[bool]] = [
        AlertRuleState.scope_type.in_(PROJECT_GLOBAL_SCOPE_TYPES),
    ]
    self_dispatched_refs = _monitored_self_dispatched_metric_refs(session, config.project_id)
    if self_dispatched_refs:
        state_criteria.append(
            or_(
                AlertRuleState.scope_type != SCOPE_METRIC,
                AlertRuleState.scope_ref.not_in(self_dispatched_refs),
            )
        )
    project_global_states = _lock_project_global_states(session, destinations, *state_criteria)
    delivery_ids, buffered_count = _dispatch_candidates(
        session,
        project_id=config.project_id,
        config=config,
        destinations=destinations,
        candidates=active_candidates,
        confirmation_only=confirmation_only,
        global_states=project_global_states,
        scan_job_id=scan_job_id,
    )
    if buffered is not None:
        buffered.append(buffered_count)
    return delivery_ids


def prepare_metric_deliveries(
    session: Session,
    project_id: uuid.UUID,
    metric_ids: Collection[uuid.UUID],
    *,
    scored_at: datetime | None = None,
) -> list[uuid.UUID]:
    """Mint NULL-scan deliveries (or buffer digest items) for just-scored fact/SQL metrics.

    The caller holds the project anomaly lock and has just scored ``metric_ids``.
    A metric whose scoring failed must not be passed, or its open incident would
    be closed wrongly.
    """
    unique_ids = list(dict.fromkeys(metric_ids))
    if not unique_ids:
        return []
    destinations = _load_enabled_alert_destinations(session, project_id)
    if not destinations:
        return []

    scope_refs = [str(metric_id) for metric_id in unique_ids]
    project_global_states = _lock_project_global_states(
        session,
        destinations,
        AlertRuleState.scope_type == SCOPE_METRIC,
        AlertRuleState.scope_ref.in_(scope_refs),
    )
    confirmation_only: set[uuid.UUID] = set()
    active_candidates: dict[tuple[str, str], AlertMatchCandidate] = dict(
        _get_active_metric_anomaly_candidates(
            session,
            project_id,
            MetricDefinition.id.in_(unique_ids),
            confirmation_only=confirmation_only,
            scored_at=scored_at or datetime.now(UTC),
        )
    )
    delivery_ids, _buffered = _dispatch_candidates(
        session,
        project_id=project_id,
        config=None,
        destinations=destinations,
        candidates=active_candidates,
        confirmation_only=confirmation_only,
        global_states=project_global_states,
        scan_job_id=None,
    )
    return delivery_ids


def _incident_history(
    session: Session,
    group_ids: set[uuid.UUID],
) -> dict[uuid.UUID, tuple[int, datetime | None]]:
    """Return ``{group_id: (sent_count, first_sent_at)}`` across ``sent`` deliveries only.

    Excludes failed deliveries readers never saw; absent groups have never been
    delivered.
    """
    if not group_ids:
        return {}
    history: dict[uuid.UUID, tuple[int, datetime | None]] = {}
    sent_at = func.coalesce(AlertDelivery.sent_at, AlertDelivery.created_at)
    for batch in chunked(sorted(group_ids)):
        rows = session.execute(
            select(
                AlertDeliveryItem.correlation_group_id,
                func.count(func.distinct(AlertDelivery.id)),
                func.min(sent_at),
            )
            .join(AlertDelivery, AlertDelivery.id == AlertDeliveryItem.delivery_id)
            .where(
                AlertDeliveryItem.correlation_group_id.in_(batch),
                AlertDelivery.status == AlertDeliveryStatus.sent.value,
            )
            .group_by(AlertDeliveryItem.correlation_group_id)
        ).all()
        for group_id, count, first in rows:
            if group_id is not None:
                history[group_id] = (int(count), optional_to_utc(first))
    return history


def _create_delivery(
    session: Session,
    config: ScanConfig | None,
    *,
    project_slug: str,
    rule: AlertRule,
    destination: AlertDestination,
    anomalies: list[AlertMatchCandidate],
    scope_names: dict[tuple[str, str], str],
    correlation_by_anomaly: dict[int, uuid.UUID],
    scan_job_id: uuid.UUID | None,
    digest: bool = False,
    detected_at_by_anomaly: dict[int, datetime] | None = None,
) -> uuid.UUID:
    """Mint one ``AlertDelivery`` and its items for ``(rule, destination)``.

    Shared by immediate dispatch and ``alert_flush``. Do not derive ``digest`` from the
    destination's cadence: a buffer drained after the cadence was cleared is still a digest.
    ``detected_at_by_anomaly`` maps ``id(anomaly)`` to when it was scored (default: now).
    """
    # Once per call and on the caller's session: this read has no cache, and the
    # digest flush calls in while it holds row locks, so a read per item would
    # take a second connection under them. It also falls back to an empty base on
    # failure, which must not differ between the items of one delivery.
    app_base_url = app_settings_service.get_runtime_config_sync(session).app_base_url
    # Project slugs are unique only within their organization; resolve once.
    org_slug = _get_org_slug(session, destination.project_id)
    # Read before the delivery row is added.
    attribution_lines = _build_attribution_lines(session, config, list(anomalies))
    # Read before the delivery is added, so it never counts itself.
    group_history = _incident_history(session, set(correlation_by_anomaly.values()))
    minted_at = datetime.now(UTC)
    detected_at_of = detected_at_by_anomaly or {}
    snapshot = _build_delivery_snapshot(
        config,
        project_slug=project_slug,
        org_slug=org_slug,
        rule=rule,
        destination=destination,
        anomalies=anomalies,
        scope_names=scope_names,
        attribution_lines=attribution_lines,
    )
    if digest:
        # The send path has no other way to tell a digest from an immediate
        # alert: by then the buffer rows are gone.
        snapshot["digest"] = True
    delivery = AlertDelivery(
        project_id=destination.project_id,
        scan_config_id=config.id if config is not None else None,
        scan_job_id=scan_job_id,
        destination_id=destination.id,
        rule_id=rule.id,
        status=AlertDeliveryStatus.pending.value,
        channel=destination.type,
        matched_count=len(anomalies),
        payload_snapshot=snapshot,
    )
    session.add(delivery)
    session.flush()

    for anomaly in anomalies:
        absolute_delta = abs(anomaly.actual_count - anomaly.expected_count)
        # Always compute via ``alert_templates.percent_delta_of`` (frontend mirror:
        # ``lib/percentDelta``). ``0.0`` when ``expected_count == 0`` is a NOT NULL
        # placeholder; renderers format it via ``format_percent_delta`` or emit
        # JSON ``null`` via ``percent_delta_or_none`` (only raw ``${percent_delta}``
        # emits the number). Uses ``abs(expected)`` so signed baselines keep a
        # positive magnitude while ``direction`` carries the sign.
        percent_delta = percent_delta_of(anomaly.actual_count, anomaly.expected_count)
        item_group_id = correlation_by_anomaly[id(anomaly)]
        prior_deliveries, first_delivered_at = group_history.get(item_group_id, (0, None))
        session.add(
            AlertDeliveryItem(
                delivery_id=delivery.id,
                scope_type=anomaly.scope_type,
                scope_ref=anomaly.scope_ref,
                scope_name=scope_names[(anomaly.scope_type, anomaly.scope_ref)],
                event_type_id=anomaly.event_type_id,
                event_id=anomaly.event_id,
                bucket=anomaly.bucket,
                direction=anomaly.direction,
                actual_count=anomaly.actual_count,
                expected_count=anomaly.expected_count,
                absolute_delta=absolute_delta,
                percent_delta=percent_delta,
                details_path=_build_alert_audit_url(
                    project_slug,
                    delivery.id,
                    org_slug=org_slug,
                    app_base_url=app_base_url,
                    scope_type=anomaly.scope_type,
                    scope_ref=anomaly.scope_ref,
                    correlation_group_id=item_group_id,
                ),
                drift_field=getattr(anomaly, "drift_field", None),
                drift_type=getattr(anomaly, "drift_type", None),
                sample_value=getattr(anomaly, "sample_value", None),
                # Only release regressions carry one (see
                # signals.py). It is snapshotted here rather than
                # read back at render time because the source rows
                # are deleted on every recalculation, so an Inbox
                # retry would otherwise render an unqualified line.
                window_from=getattr(anomaly, "window_from", None),
                correlation_group_id=item_group_id,
                detected_at=detected_at_of.get(id(anomaly), minted_at),
                group_prior_deliveries=prior_deliveries,
                group_first_delivered_at=first_delivered_at,
                # A digest line's span (``alert_flush._rehydrate``); None
                # on the immediate path, whose candidates are one bucket.
                span_from=getattr(anomaly, "span_from", None),
                span_to=getattr(anomaly, "span_to", None),
                anomalous_buckets=getattr(anomaly, "anomalous_buckets", None),
                episodes=getattr(anomaly, "episodes", None),
            )
        )
        _touch_correlation_state(
            session,
            project_id=destination.project_id,
            correlation_group_id=item_group_id,
            # A digest line's ``bucket`` is its PEAK; the incident was
            # last seen at the end of its span.
            seen_at=getattr(anomaly, "span_to", None) or anomaly.bucket,
        )
    return delivery.id


# The six columns of ``uq_alert_pending_item_scope``. Spelled out because the
# upsert names them as conflict targets and the model names them as the
# constraint — they have to stay the same list.
_PENDING_ITEM_CONFLICT_KEYS = (
    "destination_id",
    "rule_id",
    "scan_config_id",
    "scope_type",
    "scope_ref",
    "direction",
)

# Partial index ``uq_alert_pending_item_metric_scope`` (omits ``scan_config_id``).
# Required for NULL ``scan_config_id`` project-global scopes because SQL treats
# NULLs as distinct, so the six-column constraint never matches and duplicates rows.
_PENDING_ITEM_METRIC_CONFLICT_KEYS = (
    "destination_id",
    "rule_id",
    "scope_type",
    "scope_ref",
    "direction",
)


def _incident_shape_updates(
    excluded: Any,
    bucket: datetime,
    step: timedelta | None,
    score: float | None,
) -> dict[str, ColumnElement[Any]]:
    """Build SQL ``ON CONFLICT DO UPDATE`` clauses folding a reading into incident shape.

    Assumes ``bucket_not_rewound`` filtered older buckets. Same bucket keeps counts;
    within ``step`` (or unknown) continues the run; beyond starts an episode. Peak
    moves on higher ``_peak_score``, peak re-read, missing peak, or ``score is None``.
    """
    row = AlertPendingItem
    same_bucket = row.bucket == bucket
    contiguous: ColumnElement[bool] = true() if step is None else row.bucket >= bucket - step
    take_new = (
        true()
        if score is None
        else (row.peak_bucket.is_(None))
        | (row.peak_score.is_(None))
        | (row.peak_bucket == bucket)
        | (row.peak_score < score)
    )
    return {
        "run_started_at": case(
            (contiguous, func.coalesce(row.run_started_at, row.bucket)),
            else_=excluded.bucket,
        ),
        "anomalous_bucket_count": case(
            (same_bucket, row.anomalous_bucket_count),
            else_=row.anomalous_bucket_count + 1,
        ),
        "episode_count": case(
            (contiguous, row.episode_count),
            else_=row.episode_count + 1,
        ),
        "peak_bucket": case((take_new, excluded.bucket), else_=row.peak_bucket),
        "peak_actual_count": case((take_new, excluded.actual_count), else_=row.peak_actual_count),
        "peak_expected_count": case(
            (take_new, excluded.expected_count), else_=row.peak_expected_count
        ),
        "peak_score": case((take_new, excluded.peak_score), else_=row.peak_score),
    }


def _peak_score(scope_type: str, actual: float, expected: float) -> float | None:
    """Score bucket move magnitude for picking a buffered peak; ``None`` for drifts.

    Uses ``|actual - expected| / |expected|`` when ``has_baseline(expected)``,
    else ``-1 / (1 + |actual - expected|)`` in ``(-1, 0)`` so zero-baseline
    buckets rank below baselined ones. ``None`` lets the latest drift win.
    """
    if not scope_has_direction(scope_type):
        return None
    move = abs(actual - expected)
    if has_baseline(expected):
        return move / abs(expected)
    return -1.0 / (1.0 + move)


def _bucket_steps(
    session: Session,
    config: ScanConfig | None,
    anomalies: list[AlertMatchCandidate],
) -> dict[str, timedelta | None]:
    """Return bucket width per anomaly series (``""`` for scan default, metric ref overrides).

    Mirrors ``alerting_rendering.resolve_bucket_intervals`` for catalog metrics
    with their own interval. Issues one batched query only when metrics exist.
    """
    scan_step = (
        INTERVALS[config.interval].delta
        if config is not None and config.interval in INTERVALS
        else None
    )
    steps: dict[str, timedelta | None] = {"": scan_step}
    metric_ids: set[uuid.UUID] = set()
    for anomaly in anomalies:
        if anomaly.scope_type != SCOPE_METRIC:
            continue
        try:
            metric_ids.add(uuid.UUID(anomaly.scope_ref))
        except ValueError:
            continue
    if metric_ids:
        for metric_id, interval in session.execute(
            select(MetricDefinition.id, MetricDefinition.interval).where(
                MetricDefinition.id.in_(metric_ids)
            )
        ).all():
            if interval in INTERVALS:
                steps[str(metric_id)] = INTERVALS[interval].delta
    return steps


def _bucket_step_of(
    anomaly: AlertMatchCandidate, steps: dict[str, timedelta | None]
) -> timedelta | None:
    if anomaly.scope_type == SCOPE_METRIC and anomaly.scope_ref in steps:
        return steps[anomaly.scope_ref]
    return steps[""]


def _buffer_pending_items(
    session: Session,
    config: ScanConfig | None,
    *,
    rule: AlertRule,
    destination: AlertDestination,
    anomalies: list[AlertMatchCandidate],
    scope_names: dict[tuple[str, str], str],
    correlation_by_anomaly: dict[int, uuid.UUID],
    scan_job_id: uuid.UUID | None,
    now: datetime,
) -> int:
    """Upsert matched signals into ``alert_pending_items`` for the next digest window.

    One row is one incident: the key is the five components of ``_correlation_group_id``
    plus the destination. A scope that drops and then spikes keeps two rows. Do not merge
    them: ``correlation_group_id`` can name only one incident, so an inbox decision on one
    would be ignored or would silence the other. Do not delete the older row on a flip, or
    a row whose scope went quiet: ``AlertRuleState`` has no direction, so nothing offers
    that incident again and it would be lost undelivered.

    Values are copied, not referenced: each collection deletes and rewrites the anomaly
    rows. Run start, peak and episode count are computed in SQL from the row's old values,
    so two collections cannot interleave the update.
    """
    dialect = session.bind.dialect.name if session.bind is not None else "postgresql"
    insert = sqlite_insert if dialect == "sqlite" else postgresql_insert
    steps = _bucket_steps(session, config, anomalies)
    project_id = destination.project_id
    config_id = config.id if config is not None else None

    for anomaly in anomalies:
        group_id = correlation_by_anomaly[id(anomaly)]
        score = _peak_score(anomaly.scope_type, anomaly.actual_count, anomaly.expected_count)
        step = _bucket_step_of(anomaly, steps)
        # Store the same partition as ``AlertRuleState`` and the incident handle: NULL for
        # project-global scopes, else the firing config. Do not recompute it at flush time:
        # the row could then key differently from the rule state that gates it.
        scan_config_id = _scope_partition_id(anomaly.scope_type, config_id=config_id)
        statement = insert(AlertPendingItem).values(
            # Explicit ``id`` matches other Core upserts; note ``onupdate`` does
            # not fire on Core upserts (``updated_at`` is set manually below).
            id=uuid.uuid4(),
            project_id=project_id,
            destination_id=destination.id,
            rule_id=rule.id,
            scan_config_id=scan_config_id,
            scan_job_id=scan_job_id,
            source_anomaly_id=getattr(anomaly, "id", None),
            scope_type=anomaly.scope_type,
            scope_ref=anomaly.scope_ref,
            scope_name=scope_names[(anomaly.scope_type, anomaly.scope_ref)],
            event_type_id=anomaly.event_type_id,
            event_id=anomaly.event_id,
            bucket=anomaly.bucket,
            direction=anomaly.direction,
            actual_count=anomaly.actual_count,
            expected_count=anomaly.expected_count,
            drift_field=getattr(anomaly, "drift_field", None),
            drift_type=getattr(anomaly, "drift_type", None),
            sample_value=getattr(anomaly, "sample_value", None),
            window_from=getattr(anomaly, "window_from", None),
            correlation_group_id=group_id,
            observation_count=1,
            run_started_at=anomaly.bucket,
            peak_bucket=anomaly.bucket,
            peak_actual_count=anomaly.actual_count,
            peak_expected_count=anomaly.expected_count,
            peak_score=score,
            anomalous_bucket_count=1,
            episode_count=1,
        )
        shape = _incident_shape_updates(statement.excluded, anomaly.bucket, step, score)
        update_values = {
            "scan_job_id": statement.excluded.scan_job_id,
            "source_anomaly_id": statement.excluded.source_anomaly_id,
            "scope_name": statement.excluded.scope_name,
            "event_type_id": statement.excluded.event_type_id,
            "event_id": statement.excluded.event_id,
            "bucket": statement.excluded.bucket,
            "actual_count": statement.excluded.actual_count,
            "expected_count": statement.excluded.expected_count,
            "drift_field": statement.excluded.drift_field,
            "drift_type": statement.excluded.drift_type,
            "sample_value": statement.excluded.sample_value,
            "window_from": statement.excluded.window_from,
            # A Core upsert bypasses SQLAlchemy's ``onupdate``, so the age
            # sweep's column is advanced by hand.
            "updated_at": now,
            "observation_count": AlertPendingItem.observation_count + 1,
            **shape,
        }
        # A late collection of an older bucket must not overwrite newer numbers.
        # ``_latest_bucket`` applies the same rule to ``AlertRuleState.last_anomaly_bucket``.
        bucket_not_rewound = AlertPendingItem.bucket <= statement.excluded.bucket
        # Target the partial unique index when ``scan_config_id`` is NULL (SQL
        # treats NULLs as distinct); compiles identically on SQLite and Postgres.
        if scan_config_id is None:
            upsert = statement.on_conflict_do_update(
                index_elements=list(_PENDING_ITEM_METRIC_CONFLICT_KEYS),
                index_where=AlertPendingItem.scan_config_id.is_(None),
                set_=update_values,
                where=bucket_not_rewound,
            )
        else:
            upsert = statement.on_conflict_do_update(
                index_elements=list(_PENDING_ITEM_CONFLICT_KEYS),
                set_=update_values,
                where=bucket_not_rewound,
            )
        upserted_group_id = session.execute(
            upsert.returning(AlertPendingItem.correlation_group_id)
        ).scalar_one_or_none()
        # RETURNING yields nothing when the ``where`` guard above vetoed the
        # update (a late collection of an older bucket), so fall back to the
        # row that is actually there.
        if upserted_group_id is None:
            upserted_group_id = session.execute(
                select(AlertPendingItem.correlation_group_id).where(
                    AlertPendingItem.destination_id == destination.id,
                    AlertPendingItem.rule_id == rule.id,
                    # Spelled as IS NULL rather than left to ``== None`` to
                    # render itself: this branch only runs on a late-bucket
                    # collection, so a silently wrong answer here would be very
                    # hard to find.
                    AlertPendingItem.scan_config_id.is_(None)
                    if scan_config_id is None
                    else AlertPendingItem.scan_config_id == scan_config_id,
                    AlertPendingItem.scope_type == anomaly.scope_type,
                    AlertPendingItem.scope_ref == anomaly.scope_ref,
                    AlertPendingItem.direction == anomaly.direction,
                )
            ).scalar_one_or_none()

        # Keep inbox last-seen live while buffered. Touch the row's stored
        # ``correlation_group_id`` (not the recomputed one) so late-bucket
        # fallbacks or pre-existing buffered handles keep operator decisions
        # attached to the handle the digest will actually ship.
        if upserted_group_id is not None:
            _touch_correlation_state(
                session,
                project_id=project_id,
                correlation_group_id=upserted_group_id,
                seen_at=anomaly.bucket,
            )
    return len(anomalies)
