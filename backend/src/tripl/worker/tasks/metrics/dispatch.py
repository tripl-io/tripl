from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, case, func, select, true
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
from tripl.models.domain_enums import AnomalyDirection
from tripl.models.metric_definition import MetricDefinition
from tripl.models.scan_config import ScanConfig
from tripl.services import app_settings_service
from tripl.services.alerting.candidates import (
    build_alert_scope_names,
    build_event_type_by_event_id,
    load_drift_candidates,
)
from tripl.worker.tasks.alerts_pagerduty import queue_pagerduty_resolves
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
    """Whether ``cooldown_minutes`` have passed since this scope was last notified.

    Keyed on the last SUCCESSFUL notification (``alerts.py`` stamps
    ``last_notified_at`` only on a sent delivery), not on the open/close flag, so
    a scope that closes and reopens on the next collection is still inside its
    cooldown while one that reopens days later is not.

    A NULL means the operator has never been told about this scope — a cooldown
    cannot have elapsed on a message that was never sent, so it reads as elapsed
    and the first delivery goes out.
    """
    last = optional_to_utc(last_notified_at)
    if last is None:
        return True
    return now - last >= timedelta(minutes=cooldown_minutes)


# The partition a project-global scope hashes into, where a config-scoped one
# hashes its scan config id.
#
# A NON-UUID literal on purpose: no scan config id can ever render as this
# string, so the project-global id space is provably DISJOINT from every
# config-scoped one and no config can collide into a catalog metric's incident
# handle. It is also drift-proof by construction — there is no row behind it to
# be created, deleted or re-elected, which is precisely what went wrong with the
# anchor it replaces.
#
# The PROJECT ID is deliberately not hashed in its place. ``rule_id`` is already
# in the key and a rule belongs to exactly one destination, which belongs to
# exactly one project, so a project component adds no discriminating power — it
# would only put a different KIND of uuid into the slot that otherwise holds a
# config id, which is the overlap this literal exists to rule out.
# ``AlertCorrelationState`` is looked up with an explicit ``project_id`` filter
# anyway (see ``_suppressed_correlation_group_ids``).
_PROJECT_GLOBAL_PARTITION = "project-global"


def _scope_partition_id(scope_type: str, *, config_id: uuid.UUID) -> uuid.UUID | None:
    """Which partition a scope lives in: NO config if project-global, else the firing one.

    One function for the one question this module keeps asking, because all
    three answers have to agree: the ``AlertRuleState`` a run writes, the
    ``AlertPendingItem`` it buffers, and the incident handle
    ``_correlation_group_id`` hashes. A ``metric`` scope is project-global — its
    anomaly row carries a NULL ``scan_config_id`` of its own — so all three store
    or hash nothing for the config, and every scan's run converges on one state
    row, one cooldown clock and one incident. Converges even when those runs are
    concurrent: sharing a row across workers is what makes its creation a race,
    which ``_claim_rule_state`` settles in the database rather than in the load.

    They used to disagree. The state and the buffer were keyed project-wide while
    the handle hashed the FIRING config, so a three-scan project minted three
    handles for one project-global scope: an Inbox acknowledgement or mute on one
    of them left the other two paging on the next collection, and the Inbox
    listed up to N rows for a single incident.

    ``services/_alerting_deliveries`` asks the same question of the
    false-positive ratchet and answers it the same way.

    ``lifecycle`` (GH #258) is project-global for the same reason: a finding
    hangs on an event, not on a scan, and EVERY config's run emits the open
    findings as candidates. Stored under NULL, those runs converge on one state
    and ``_claim_rule_state``'s converging INSERT lets exactly one of them send,
    so a three-scan project alerts once per finding — with no "anchor" config to
    elect, and so nothing to re-elect when a config is created or deleted.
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
    """The stable handle for one ongoing incident: one rule, one scope, one direction.

    The BUCKET is deliberately absent. While it was part of the key, every hour
    of the same incident was a brand-new group and nothing the user did in the
    inbox survived the next collection: acknowledging, resolving or muting
    silenced exactly the bucket already delivered, and an hour later an unseen
    group alerted again. Leaving it out makes the group live as
    long as the incident does, and it must stay out.

    The SCOPE is present because ``_SUPPRESSING_INBOX_STATUSES`` gates the whole
    group. Keyed on scan_config:rule:direction alone, one inbox action would silence
    every other scope the rule watches.

    ``_release_incident_decisions`` releases the handle when the scope fires a new
    incident, so an old decision never silences it.

    ``scan_config_id`` is the scope's PARTITION, not "the config collecting right
    now": a NULL is the project-global one, which is what a ``metric`` scope
    stores in its state row and its buffered row (``_scope_partition_id``). It
    renders through ``_PROJECT_GLOBAL_PARTITION`` rather than through ``None``'s
    repr, so the string that is hashed says what it means and cannot be produced
    by any scan config id. Callers pass the partition, never a config id "for a
    metric scope anyway" — that is the bug this rule replaced.
    """
    partition = _PROJECT_GLOBAL_PARTITION if scan_config_id is None else str(scan_config_id)
    return uuid.uuid5(
        _CORRELATION_NAMESPACE,
        f"{partition}:{rule_id}:{scope_type}:{scope_ref}:{direction}",
    )


# Statuses that stop re-delivery. ``acknowledged`` means "seen, being worked on"
# — it belongs here: an operator who acked an incident and kept getting paged
# for it every hour reported the inbox as decorative, which it was, since ack
# was the one action with no effect on delivery at all.
_SUPPRESSING_INBOX_STATUSES = ("acknowledged", "resolved", "false_positive", "muted")


def _suppressed_correlation_group_ids(
    session: Session,
    *,
    project_id: uuid.UUID,
) -> set[uuid.UUID]:
    now = datetime.now(UTC)
    rows = session.execute(
        select(AlertCorrelationState).where(
            AlertCorrelationState.project_id == project_id,
            AlertCorrelationState.status.in_(_SUPPRESSING_INBOX_STATUSES),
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
    """The gate for an active state whose last send never landed (NULL ``last_notified_at``).

    The re-send that recovers a delivery which never landed. A NEWER bucket is
    news and always goes; the same reading does not while a delivery for this
    very incident is still queued (a worker backlog, or the reaper's retry of a
    transient failure): that one will land, and a sibling minted beside it
    doubled the alert.
    """
    return _bucket_is_newer(bucket, last_anomaly_bucket) or not _incident_delivery_pending(
        session,
        project_id=project_id,
        correlation_group_id=correlation_group_id,
    )


def _incident_fired_at(state: AlertRuleState, anomaly: AlertMatchCandidate) -> datetime:
    """When the firing behind a delivered anomaly began, for ``_release_incident_decisions``.

    The EARLIER of the rule state's ``opened_at`` and the anomaly's bucket. A
    decision taken at or after either one stays: after ``opened_at`` it was made
    during this very incident (an incident that kept firing keeps its old
    ``opened_at``); after the bucket it is about the reading that is still
    firing (a volume scope closes and re-enters on the same old bucket, which is
    not news). Only a decision older than both is about a previous incident.
    """
    opened_at = optional_to_utc(state.opened_at) or datetime.now(UTC)
    return min(opened_at, to_utc(anomaly.bucket))


def _release_incident_decisions(
    session: Session,
    *,
    project_id: uuid.UUID,
    fired_at_by_group: Mapping[uuid.UUID, datetime],
) -> set[uuid.UUID]:
    """Release the inbox decision on exactly these handles (never a mute in force).

    ``fired_at_by_group`` maps each handle to when the firing that releases it
    began. A decision taken AT OR AFTER that instant belongs to the incident
    that is still firing, and stays: a
    person acknowledging an incident that keeps firing is not undone by the
    next collection. Handles are per direction, so the opposite direction of a
    scope is never released by this one's firing.

    A mute in force stays, timed or indefinite: "muted until T" means "do not
    tell me before T" whatever the signal does, and a NULL ``muted_until`` is
    "muted until I unmute", not an expiry in the past. A lapsed mute is also
    reopened by ``_suppressed_correlation_group_ids``.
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


# The two columns of ``uq_alert_correlation_state_project_group``. Spelled out
# because the claim below names them as conflict targets while the model names
# them as the constraint — they have to stay the same list, exactly as
# ``_RULE_STATE_CONFLICT_KEYS`` and ``_PENDING_ITEM_CONFLICT_KEYS`` do for the
# tables either side of this one.
#
# Named as COLUMNS and not as the constraint. ``ON CONFLICT ON CONSTRAINT`` is
# PostgreSQL-only syntax while SQLite's upsert accepts a column list only, so a
# constraint name here would compile in production and fail in the unit suite.
# There is no partial-index arm to branch on the way the other two have: both
# columns are NOT NULL, so this one constraint answers for every row.
_CORRELATION_STATE_CONFLICT_KEYS = ("project_id", "correlation_group_id")


def _touch_correlation_state(
    session: Session,
    *,
    project_id: uuid.UUID,
    correlation_group_id: uuid.UUID,
    seen_at: datetime,
) -> None:
    """Keep an incident's inbox row alive, converging when a peer opens it first.

    This was a select-then-``session.add``, and since a later fix its two
    halves can be executed by two workers at once. ``check_metrics_due``
    dispatches ``collect_metrics.delay(str(config.id), str(job.id))`` per CONFIG,
    so two configs of one project collect in parallel; the handle they touch is
    ``_correlation_group_id``, which hashes the scope's PARTITION, and for a
    project-global ``metric`` scope that partition is the same NULL in both runs.
    The two used to hash their own firing config and write different rows — the
    bug that fix addressed — so agreeing on ONE handle is the point of that
    change, and it is also what turned the first touch of a handle into a race.

    ``_claim_rule_state`` does not serialize this one. Its key is the rule state,
    which carries no ``direction``, while the incident handle does — so a scope
    that dropped in the morning and spikes in the afternoon reuses the single
    state row it already has (both runs take the branch for an EXISTING state,
    where nothing is claimed) and then touches a second, brand-new handle. That
    flip is the common case rather than a corner: 106 of 223 live scopes fired in
    BOTH directions inside one day, recorded at ``_buffer_pending_items``.

    ``uq_alert_correlation_state_project_group`` is a plain, non-deferrable
    unique constraint, so the loser of that race raised
    IntegrityError at the next flush, inside ``_prepare_alert_deliveries``, which
    nothing wraps in a savepoint. That took the whole ``collect_metrics`` run
    down with it: the anomaly recalculation, the cooldown updates and every
    delivery for every scope of that scan. The same blast radius as the rule
    state race one table over, and reachable for the same reason.

    INSERT ... ON CONFLICT DO NOTHING and a re-read, the shape
    ``_claim_rule_state``, ``_buffer_pending_items`` and ``detect.py`` already
    use. Not a ``begin_nested()`` savepoint: that flushes the caller's pending
    work at ROOT level on the way in — the reason
    ``_event_identity.insert_event_claiming_identity`` has to flush ABOVE its own
    ``try`` — and both call sites reach this function holding unflushed ORM work
    (the delivery path an unflushed ``AlertDeliveryItem``, the buffer path the
    rule-state rows the send gate has just left dirty), whose own failure would
    then surface inside the ``try`` and be read as this row's collision.

    DO NOTHING rather than DO UPDATE, because the row already there is the
    OPERATOR's: ``status``, ``muted_until``, ``note``, ``acted_at``,
    ``acted_by`` and ``false_positive_count`` are what an inbox action wrote
    (``_alerting_deliveries._apply_inbox_action_to_state``), and a collection has
    no business restating any of them. Only ``last_seen_at`` moves, and it moves
    in PYTHON after the re-read rather than in a SET clause: the two backends
    have no shared spelling of a maximum. PostgreSQL has ``GREATEST``, SQLite has
    a two-argument ``max()``, and they disagree precisely where it matters —
    ``GREATEST`` ignores a NULL argument while SQLite's ``max()`` returns NULL if
    any argument is NULL, so the same SET clause would set the timestamp on a
    never-seen row in production and ERASE it in the unit suite.

    ``last_seen_at`` is left to the INSERT on the winning path and never
    re-compared there, which is what the early return is for: the row the
    statement just wrote already holds ``seen_at``, so there is nothing to take a
    maximum against and no second statement worth spending.

    A re-read that finds NOTHING is left alone. ``AlertCorrelationState`` is
    never pruned outside a demo, and a demo's prune takes only a state quiet past
    the retention horizon (``demo_runtime._prune_retention``) and no longer
    seen, so the only way to lose the holder between two statements of one
    transaction is the project being deleted underneath the run and taking the
    row with it by cascade. The guard is here because the collection this
    function is a detail of is worth more than one incident's last-seen stamp.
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
    # A second statement on purpose. Under READ COMMITTED it takes a fresh
    # snapshot, which is what lets it see a row this transaction's own INSERT
    # could not: on PostgreSQL the peer may still be UNCOMMITTED when the claim
    # above runs, and ON CONFLICT waits for it to commit or abort, so by the time
    # control reaches here the winner's row is visible either way.
    state = session.execute(
        select(AlertCorrelationState).where(
            AlertCorrelationState.project_id == project_id,
            AlertCorrelationState.correlation_group_id == correlation_group_id,
        )
    ).scalar_one_or_none()
    if state is None:
        return
    # The maximum, written as a guarded assignment rather than ``max(...)`` so
    # the value STORED is the one that was read rather than a normalised copy of
    # it. Only the COMPARISON is normalized to UTC: ``last_seen_at`` and
    # every ``bucket`` that reaches ``seen_at`` are plain
    # ``DateTime(timezone=True)`` columns rather than the module's ``UtcDateTime``
    # decorator, so a driver that drops tzinfo hands back a naive value on one
    # side of this while a caller holding an aware one raises on the comparison
    # alone. Postgres hands back aware values and SQLite naive ones, which is why
    # every mute-expiry and cooldown check in this module normalizes first.
    stored = optional_to_utc(state.last_seen_at)
    observed = to_utc(seen_at)
    if stored is None or stored < observed:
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
    """Open a scope's state row, and say whether THIS run is the one that opened it.

    ``created`` is the send claim. Exactly one of the runs racing for a
    ``(rule, partition, scope)`` can insert it, and that run is the one that
    notifies; a run that loses adopts the row already there and stays quiet for
    this collection instead of shipping the peer's alert a second time.

    The load in ``_prepare_alert_deliveries`` is NOT an existence check that can
    be trusted to still hold at the insert. ``check_metrics_due`` dispatches
    ``collect_metrics.delay(config_id, job_id)`` per CONFIG, so two configs of
    one project collect in parallel workers, and a ``metric`` scope's state is
    shared by all of them (it stores the project-global NULL partition — see
    ``_scope_partition_id``). Both runs' loads can miss the row and both then
    insert it. The config-partitioned scopes race the same way whenever a manual
    replay overlaps the scheduled collection of the same config, which is the
    concurrency ``detect.py`` already upserts its anomaly rows against.

    Before ``uq_alert_rule_state_metric_scope`` existed the loser merely wrote a
    SECOND project-global row — one cooldown clock per config, the duplicate the
    index was added to forbid. With the index the loser's INSERT raises
    IntegrityError instead, and nothing wraps ``_prepare_alert_deliveries`` in a
    savepoint, so that failure takes the whole ``collect_metrics`` run down with
    it: the anomaly recalculation, the cooldown updates and every delivery for
    every scope of that scan, on every collection for as long as the scope keeps
    firing. Same blast radius as the oversized ``scope_name``,
    reached from a different direction.

    INSERT ... ON CONFLICT rather than a SAVEPOINT and a re-select, which is the
    shape ``_buffer_pending_items`` and ``detect.py`` already use, and the choice
    is not only taste: a statement that converges raises nothing, so there is no
    ``except`` here for someone else's failure to land in.
    ``_event_identity.insert_event_claiming_identity`` has to flush the caller's
    pending work ABOVE its ``try`` precisely because ``begin_nested()`` performs
    that flush itself, at ROOT level, and a caller's own failing row would
    otherwise be read as this function's collision.

    DO NOTHING rather than DO UPDATE, unlike the buffer's upsert: the row that is
    already there is the authority, and what it holds is the cooldown clock
    (``opened_at``, ``last_notified_at``, ``last_notified_delivery_id``). An
    update would stamp this run's fresh ``now`` over the timer the shared row
    exists to keep, which is that reset wearing another hat.

    WHICH unique index this conflicts against depends on the partition, the same
    branch ``_buffer_pending_items`` makes for the buffer. A NULL config escapes
    the four-column constraint entirely (SQL treats NULLs as DISTINCT), so the
    metric arm names the partial index and has to repeat its predicate through
    ``index_where``. Both arms compile identically on SQLite and PostgreSQL — the
    dialect only picks the ``insert()`` construct.

    On PostgreSQL the peer may still be UNCOMMITTED when this runs: ON CONFLICT
    waits for it to commit or abort, so the re-read below sees the winner's row
    either way, and if the peer aborted this INSERT lands and ``created`` is
    True. The re-read is a second statement on purpose — under READ COMMITTED it
    takes a fresh snapshot, which is what lets it see a row this transaction's
    earlier load could not.

    Returns ``(None, False)`` when the holder we lost to is gone by the time of
    the re-read — ``_alerting_destinations.clear_rule_states`` wipes a rule's
    states when its destination or the rule itself is disabled. There is nothing
    to converge on and nothing worth inserting for a rule that is going away, so
    the caller skips the scope for this collection.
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
    config: ScanConfig,
    rule: AlertRule,
    anomaly: AlertMatchCandidate,
    state: AlertRuleState | None,
    *,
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
        # The INSERT is the send claim, not the caller's lookup: a worker on a
        # sibling config can open the same project-global state in between. The
        # loser converges on that row and stays quiet, which swallows nothing: a
        # peer whose delivery never lands leaves the NULL ``last_notified_at``
        # that re-sends below. No row at all: the rule is being deleted.
        state, created = _claim_rule_state(
            session,
            rule_id=rule.id,
            scan_config_id=_scope_partition_id(anomaly.scope_type, config_id=config.id),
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
            project_id=config.project_id,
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
    config: ScanConfig,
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
    """The send gate: deliver or buffer ``matched`` for one rule; ``(ids, buffered)``.

    Every path that raises an alert goes through here, so cooldown, mute, reopen
    and inbox suppression are decided once. It never closes a state: only a
    caller that saw every candidate of the rule can tell which scopes went quiet.

    ``load_state`` answers for a ``(scope_type, scope_ref)`` of this rule.
    ``suppressed_group_ids`` is shared by a run's rules and shrinks in place as
    new firings release older inbox decisions.
    """
    # A destination on a cadence holds its alerts in ``alert_pending_items`` until
    # the digest is minted, and the cadence is its rate limiter. Applying the
    # rule's cooldown as well would put two limiters of the same period in series:
    # the clock starts when a digest is SENT, just after the fire instant, so the
    # next day's collections fall seconds short and every other digest is empty.
    cooldown_applies = destination.delivery_schedule_cron is None

    to_send: list[AlertMatchCandidate] = []
    correlation_by_anomaly: dict[int, uuid.UUID] = {}
    fired_at_by_group: dict[uuid.UUID, datetime] = {}
    for anomaly in matched:
        # Every item gets a handle, a solitary one too: the inbox lists only items
        # that have one. It hashes the PARTITION the scope's rows store, not the
        # config collecting now, or each scan of a project would mint its own
        # handle for one project-global scope and an inbox ack would miss the rest.
        group_id = _correlation_group_id(
            scan_config_id=_scope_partition_id(anomaly.scope_type, config_id=config.id),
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
        session, project_id=config.project_id, fired_at_by_group=fired_at_by_group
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
    # "Immediately", ``_alerting_destinations.update_destination`` splits these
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
    candidates.update(
        _get_active_metric_anomaly_candidates(session, config, confirmation_only=confirmation_only)
    )
    candidates.update(
        ((candidate.scope_type, candidate.scope_ref), candidate)
        for candidate in load_drift_candidates(session, live_candidate_rows(session, config))
    )
    # "Data is late" (issue #269): at most one candidate per scan config, gated
    # by ``include_source_freshness`` in ``rule_matches_anomaly``.
    candidates.update(_get_source_freshness_candidates(session, config, freshness_as_of))
    # Event lifecycle findings (GH #258): one candidate per open finding, gated
    # by ``include_lifecycle``. Every config emits them; their states live in
    # the project-global partition, so a multi-scan project alerts once.
    candidates.update(_get_lifecycle_candidates(session, config))
    return candidates, confirmation_only


def _lock_project_global_states(
    session: Session, destinations: list[AlertDestination]
) -> defaultdict[uuid.UUID, list[AlertRuleState]]:
    """The enabled rules' project-global states by rule id, locked until commit.

    They are shared by every config's collection, and the send gate decides from
    what is read here: the lock makes a parallel run re-read what this one wrote.
    One statement in one order for all rules, so two runs cannot take these locks
    crosswise.
    """
    states: defaultdict[uuid.UUID, list[AlertRuleState]] = defaultdict(list)
    for state in session.execute(
        select(AlertRuleState)
        .where(
            AlertRuleState.rule_id.in_(
                [rule.id for dest in destinations for rule in dest.rules if rule.enabled]
            ),
            AlertRuleState.scan_config_id.is_(None),
            AlertRuleState.scope_type.in_(PROJECT_GLOBAL_SCOPE_TYPES),
        )
        .order_by(AlertRuleState.rule_id, AlertRuleState.scope_type, AlertRuleState.scope_ref)
        .with_for_update()
    ).scalars():
        states[state.rule_id].append(state)
    return states


def _close_quiet_states(
    session: Session,
    config: ScanConfig,
    rule: AlertRule,
    states: Mapping[tuple[str, str], AlertRuleState],
    *,
    matched_keys: set[tuple[str, str]],
    now: datetime,
) -> None:
    """Close the rule's active states whose scope no longer matches.

    PagerDuty resolves are queued for the transition only, so a scope that stays
    quiet is resolved once. A state carries no direction, so both directions'
    handles are offered; only the ones that paged are acted on.

    A scope going quiet does NOT release its inbox decision: a resolved incident
    stays resolved until the scope fires again (``dispatch_candidates_for_rule``).
    """
    just_closed: list[tuple[str, str]] = []
    for key, state in states.items():
        if state.is_active and key not in matched_keys:
            state.is_active = False
            state.closed_at = now
            just_closed.append(key)
    if just_closed:
        queue_pagerduty_resolves(
            session,
            config.project_id,
            [
                _correlation_group_id(
                    scan_config_id=_scope_partition_id(scope_type, config_id=config.id),
                    rule_id=rule.id,
                    scope_type=scope_type,
                    scope_ref=scope_ref,
                    direction=direction.value,
                )
                for scope_type, scope_ref in just_closed
                for direction in AnomalyDirection
            ],
        )


def _prepare_alert_deliveries(
    session: Session,
    config: ScanConfig,
    *,
    scan_job_id: uuid.UUID | None,
    buffered: list[int] | None = None,
    freshness_as_of: datetime | None = None,
) -> list[uuid.UUID]:
    """Mint deliveries for immediate destinations, buffer for scheduled ones.

    ``freshness_as_of`` is the instant the source-freshness candidate is judged
    at (default: now). ``collect_metrics`` passes the clock its own hold was
    judged at (``freshness.live_judgement_clock``).

    ``buffered`` is an out-parameter rather than a second return value so every
    existing call site keeps working unchanged: it appends the number of alerts
    held for a later digest, which is otherwise invisible from outside the
    database. ``alerts_queued == 0`` alone cannot distinguish
    "held 12" from "nothing matched", and on a cadence that is the difference
    between working and silently swallowing every alert.
    """
    destinations = _load_enabled_alert_destinations(session, config.project_id)
    if not destinations:
        return []

    active_candidates, confirmation_only = _load_active_candidates(
        session, config, freshness_as_of=freshness_as_of
    )
    now = datetime.now(UTC)
    project_slug = _get_project_slug(session, config.project_id)
    scope_names = build_alert_scope_names(session, list(active_candidates.values()))
    # Event-anchored candidates store a NULL event_type_id on purpose; without
    # this map an ``event_type`` filter is silently inert for every one of them.
    event_type_by_event_id = build_event_type_by_event_id(session, active_candidates.values())
    delivery_ids: list[uuid.UUID] = []
    buffered_count = 0
    suppressed_group_ids = _suppressed_correlation_group_ids(
        session,
        project_id=config.project_id,
    )
    project_global_states = _lock_project_global_states(session, destinations)

    for destination in destinations:
        for rule in (rule for rule in destination.rules if rule.enabled):
            # Two disjoint partitions: this config's own states, and the
            # project-global ones every config's run shares. A miss is not a
            # race-safe existence check; ``_claim_rule_state`` settles that.
            existing_states = {
                (state.scope_type, state.scope_ref): state
                for state in session.execute(
                    select(AlertRuleState).where(
                        AlertRuleState.rule_id == rule.id,
                        AlertRuleState.scan_config_id == config.id,
                        AlertRuleState.scope_type.not_in(PROJECT_GLOBAL_SCOPE_TYPES),
                    )
                ).scalars()
            }
            for state in project_global_states[rule.id]:
                existing_states[(state.scope_type, state.scope_ref)] = state

            matched = [
                candidate
                for candidate in active_candidates.values()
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

    if buffered is not None:
        buffered.append(buffered_count)
    return delivery_ids


def _incident_history(
    session: Session,
    group_ids: set[uuid.UUID],
) -> dict[uuid.UUID, tuple[int, datetime | None]]:
    """``{group: (earlier sent deliveries, when the first was sent)}``.

    Only ``sent`` deliveries count: a failed one never reached a reader, so a
    line calling the incident "recurring" on its strength would claim a
    history nobody saw, which is also why this can be lower than the inbox
    card's count of every delivery. The group already names the rule, and a
    rule has one destination, so these are the deliveries this destination's
    readers were sent. A group absent from the result has never been delivered.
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
    config: ScanConfig,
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
    """Mint the one AlertDelivery and its AlertDeliveryItem rows for a (rule, destination).

    One delivery whatever the item count and the channel. Telegram's per-message
    ceiling is met at send time, where ``alerts_messages.split_telegram_messages``
    measures the finished text and sends as many messages as it takes.

    ``digest`` marks the delivery for the digest layout. The caller passes it
    because the destination's cadence column cannot answer it: the flush's drain
    arm ships a real digest from a destination whose cadence is already gone.

    ``detected_at_by_anomaly`` says when each candidate's numbers were scored,
    keyed like ``correlation_by_anomaly``. The immediate path leaves it out:
    it delivers what this collection just scored, so the moment is now. The
    digest flush passes the time each buffered line was last updated.

    The immediate path (``dispatch_candidates_for_rule``) and the scheduled
    flush (``worker/tasks/alert_flush.py``) mint deliveries
    through ONE code path. That matters more than it looks: this is where the
    three machine-readable encodings of a delivery are born together — the
    ``payload_snapshot`` JSON, the ``AlertDeliveryItem`` rows, and the counts on
    the delivery itself. A second implementation
    for digests would be a second chance for them to disagree.
    """
    # Once per call and on the caller's session: this read has no cache, and the
    # digest flush calls in while it holds row locks, so a read per item would
    # take a second connection under them. It also falls back to an empty base on
    # failure, which must not differ between the items of one delivery.
    app_base_url = app_settings_service.get_runtime_config_sync(session).app_base_url
    # The organization every link of this delivery names (F20 PR8): a project
    # slug alone is unique only inside its organization. Once, like the base.
    org_slug = _get_org_slug(session, config.project_id)
    # Read before the delivery row is added (GH #255).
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
        project_id=config.project_id,
        scan_config_id=config.id,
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
        # 0.0 at a zero baseline is a PLACEHOLDER, not a measurement:
        # the ratio is undefined and the column is NOT NULL. Nothing
        # may emit it as it stands. Readers go through one of two
        # encodings of the same gate: humans get the words via
        # ``alert_templates.format_percent_delta`` (the message's
        # ${percent_delta_label}, the AI prompt) or the frontend's
        # ``lib/percentDelta`` mirror; machines get JSON ``null`` via
        # ``alert_templates.percent_delta_or_none`` (the generic
        # webhook body, ``payload_snapshot``). The percent gate admits
        # the class on purpose; printing the
        # placeholder reported the largest possible relative move as
        # the smallest.
        # The one deliberate exception is the raw ${percent_delta}
        # template variable, whose documented contract is a bare
        # number; see ``alerts_messages._build_item_template_context``.
        #
        # ZERO is the placeholder condition, not "not positive". A
        # signed catalog metric has a real baseline at -100 and a real
        # 200% move to -300, and the matcher already reads it that way
        # (``alerting_matching.rule_matches_anomaly``: ``abs(expected)``
        # against min_expected_count, ``absolute_delta / abs(expected)``
        # against min_percent_delta) — so a rule fires
        # BECAUSE the move is 200% and storing 0.0 for it reproduced
        # exactly the earlier misreport against a real baseline.
        # The divisor is the MAGNITUDE so the ratio stays a size rather
        # than flipping sign with the level; direction is carried by
        # ``direction``/``actual_count`` and never by this field.
        #
        # Writing the measured number here is what made the readers
        # fixable at all: the column is frozen history and every surface
        # renders it back at read time, so a row stored as 0.0 could never
        # be recovered, while a row stored as 200.0 renders correctly.
        #
        # There is no per-reader copy of this test left to enumerate. The
        # definition is ``alert_templates.has_baseline`` /
        # ``percent_delta_of`` — a leaf module importing only
        # ``tripl.models.*``, so every backend surface can and does route
        # through it: this writer, the audit snapshot
        # (``alert_payload._build_delivery_snapshot``), the message and
        # digest renderers in ``worker/tasks/alerts_messages``,
        # ``services._alerting_deliveries``, ``schemas/alerting``'s response
        # validators, ``services.alerting_service.simulate_rule`` and the
        # demo builder. Only the frontend restates it, in
        # ``lib/percentDelta.hasBaseline``, because it cannot import Python;
        # both sides are pinned against the same grid of baselines
        # (``tests/test_metric_scope_purge.py``, ``lib/percentDelta.test.ts``).
        #
        # Add a reader, route it through the helper — do not re-derive the
        # ratio here or anywhere else.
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
            project_id=config.project_id,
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

# The five columns of ``uq_alert_pending_item_metric_scope``: the same key minus
# the config, because a ``metric`` scope stores NULL there and SQL treats NULLs
# as DISTINCT. The six-column constraint above can therefore NEVER fire for one,
# so the upsert has to target the partial index instead — the trap ``detect.py``
# documents for MetricAnomaly and solves the same way. Missing this does not
# raise: it buffers a second row on every collection and duplicates the digest
# line.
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
    """The SET clauses that fold one more reading into a buffered row's shape.

    Every column reference is the row's OLD value (ON CONFLICT DO UPDATE reads
    them all before any is written); ``bucket``, ``step`` and ``score`` are the
    new reading's, bound as parameters. The upsert's ``bucket_not_rewound``
    guard has already ruled out a bucket older than the row's latest, so the
    new bucket is either the same one re-collected or a later one.

    * Same bucket: no new bucket, no new run; the reading may still grow, so
      a peak AT that bucket takes the newer numbers.
    * The next bucket (at most ``step`` later): the run continues.
    * Further on: a new run starts at this bucket and the episode count grows.
      With ``step`` unknown nothing is called a gap — a run is never split on a
      guess.

    The peak moves when the new reading ranks above it (``_peak_score``), when
    it re-reads the peak's own bucket, when the row has no peak yet, or always
    for a drift, whose ``score`` is None.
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
    """How far one bucket moved, for picking a buffered row's peak; None for a drift.

    The relative move ``|actual - expected| / |expected|`` — the measure the
    percent gate and the digest's "worst" both rank by — so the peak a line
    quotes is the bucket its percent is largest at. A bucket with NO baseline
    has no ratio (``has_baseline``) and ranks below every bucket that has one,
    by its absolute move among its own kind: ``-1 / (1 + move)`` stays inside
    ``(-1, 0)`` and grows with the move. Ranked the other way, one
    zero-baseline hour would make the whole line "new" and drop it out of the
    up/down groups and the headline.

    A drift (``scope_has_direction`` false) went neither up nor down and its
    counts are row counts, so it has no peak: None makes every newer reading
    win, which keeps a drift line's bucket the latest one, as before.
    """
    if not scope_has_direction(scope_type):
        return None
    move = abs(actual - expected)
    if has_baseline(expected):
        return move / abs(expected)
    return -1.0 / (1.0 + move)


def _bucket_steps(
    session: Session,
    config: ScanConfig,
    anomalies: list[AlertMatchCandidate],
) -> dict[str, timedelta | None]:
    """The bucket width of each anomaly's series, keyed by ``scope_ref`` for metrics.

    The scan's interval, except for a catalog metric that collects on its own
    (a daily ``fact`` metric alerting through an hourly scan) — the same rule
    ``alerts_messages.resolve_bucket_intervals`` applies when it labels the
    line. Returned under the key ``""`` for every non-metric scope. One batched
    query, only when a metric scope is in the batch.
    """
    scan_step = INTERVALS[config.interval].delta if config.interval in INTERVALS else None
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
    config: ScanConfig,
    *,
    rule: AlertRule,
    destination: AlertDestination,
    anomalies: list[AlertMatchCandidate],
    scope_names: dict[tuple[str, str], str],
    correlation_by_anomaly: dict[int, uuid.UUID],
    scan_job_id: uuid.UUID | None,
    now: datetime,
) -> int:
    """Hold matched signals for this destination's next digest window.

    Upsert, not insert: a scope that keeps firing is re-offered on every
    collection, and each one overwrites its buffered row with the newest
    numbers, so a scope firing all day occupies exactly one line — ONE PER
    DIRECTION. The key is ``_correlation_group_id``'s five components plus the
    destination, ``direction`` among them, so one buffered row stands for
    exactly one incident and one Inbox card.

    A scope that DROPPED at 03:00 and SPIKED at 11:00 therefore buffers two
    rows and ships two lines, one in each of the digest's two groups. That is
    the intended reading — two real movements, two incidents, two things an
    operator can acknowledge separately — and it is the common case rather than
    a corner: 106 of 223 live scopes fired in BOTH directions inside one day
    (``models/alert_rule``).

    Collapsing the pair was proposed both ways and neither is available:

    * DROP ``direction`` from the key and one row stands for two incidents
      while ``correlation_group_id`` is a single column that can name only one.
      ``alert_flush._build_digest`` filters on exactly that value, so whichever
      handle survived, an acknowledgement of the drop would either be ignored
      or silently swallow the spike nobody acknowledged.
    * DELETE the sibling on a flip and an incident that was already buffered is
      destroyed before it is ever delivered, which nothing re-offers:
      ``AlertRuleState`` carries no direction, so the flipped scope is already
      reusing that one state row, and ``last_notified_at`` is stamped only on a
      SENT delivery.

    So the digest is every incident that fired inside the window, each with its
    OWN latest numbers — not a snapshot of what is broken at the fire instant.
    Nothing prunes a buffered row when its scope falls quiet either (the only
    deletes are this flush's own claim, the 14-day sweep, the service discarding
    the whole buffer when the destination is disabled, and — when its cadence is
    cleared — the service discarding only the PART of the buffer whose scopes
    the immediate path provably re-delivers, which is that same trap avoided on
    the other side of the handoff), so a scope that fired once at 03:00 and
    stopped still ships that 03:00 line. The flipped drop is no staler than that one: it is its
    incident's last true reading.

    Values are snapshotted rather than referenced. ``_recalculate_*`` deletes
    and rewrites the anomaly rows on every collection, so by flush time the row
    this was built from is gone; ``AlertDeliveryItem.window_from`` carries the
    same warning for the same reason.

    ONE ROW, BUT NOT ONE HOUR. Overwriting the numbers alone made a 14:00–16:00
    spike ship as "16:00" with the 16:00 reading, and two separate spikes of one
    scope at 11:00 and 20:00 ship as 20:00 only. The same upsert therefore also
    keeps the incident's shape (``AlertPendingItem.run_started_at`` and below):
    the first bucket of the current run, the peak bucket and its reading, how
    many distinct anomalous buckets were seen and how many separate runs they
    formed. A bucket more than one bucket interval after the last one starts a
    new run. Every one of those is computed in SQL from the row's OLD values,
    which ON CONFLICT DO UPDATE reads for every SET expression alike, so it
    needs no read-modify-write and two collections cannot interleave it.

    The key is unchanged, deliberately: the incident is still one line and one
    Inbox card; it now says how long it lasted and where it peaked.
    """
    dialect = session.bind.dialect.name if session.bind is not None else "postgresql"
    insert = sqlite_insert if dialect == "sqlite" else postgresql_insert
    steps = _bucket_steps(session, config, anomalies)

    for anomaly in anomalies:
        group_id = correlation_by_anomaly[id(anomaly)]
        score = _peak_score(anomaly.scope_type, anomaly.actual_count, anomaly.expected_count)
        step = _bucket_step_of(anomaly, steps)
        # Mirror AlertRuleState's key exactly — one helper answers for both, and
        # for the incident handle the caller minted: a metric scope is
        # project-global and carries no config, everything else carries the
        # firing one. Recomputing this at flush time instead would be wrong — the
        # buffered row would then key differently from the rule state that gates
        # it.
        scan_config_id = _scope_partition_id(anomaly.scope_type, config_id=config.id)
        statement = insert(AlertPendingItem).values(
            # Redundant, and kept only for symmetry with this package's other
            # Core upserts — detect.py, metric_rows.py and schema_drift.py all
            # spell out an ``id`` too. UUIDMixin's ``default=uuid.uuid4`` is an
            # ordinary Core ``Column.default``, which SQLAlchemy renders into
            # the INSERT by itself when the column is left out of ``values()``.
            # Do not generalise that to the ``onupdate`` note on the SET clause
            # below: a column default and an ``onupdate`` are different
            # mechanisms, and only the first survives a Core upsert.
            id=uuid.uuid4(),
            project_id=config.project_id,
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
        # Never let a late collection of an OLDER bucket rewind the numbers a
        # newer one already wrote — the same stance ``last_anomaly_bucket =
        # max(...)`` takes in the send gate.
        bucket_not_rewound = AlertPendingItem.bucket <= statement.excluded.bucket
        # WHICH unique index this conflicts against depends on what the row
        # stores, the same branch ``detect.py`` makes for MetricAnomaly. A NULL
        # config escapes the six-column constraint entirely (SQL treats NULLs as
        # DISTINCT), so a metric scope names the partial index instead and has
        # to repeat its predicate through ``index_where``. No second
        # sqlite/postgres arm is needed the way detect.py has one: the dialect
        # was already chosen above and this call compiles identically on both.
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

        # Keep the incident's inbox last-seen live while it waits, so an
        # operator can still acknowledge or mute it before the digest ships.
        #
        # Touch the id the ROW ended up carrying, not the one just computed.
        # Now the two AGREE by construction — both hash the
        # partition this row stores — so a second scan collecting the same
        # project-global metric recomputes the handle already buffered instead of
        # minting one of its own, which is what used to leave a stray
        # AlertCorrelationState holding a decision the digest could never honour.
        #
        # The read-back stays anyway, because two cases still hand back a
        # DIFFERENT id: the late-bucket fallback above (whatever an earlier
        # collection stored), and a row buffered by a worker from before that change
        # during a rolling deploy, which carries the old firing-config hash until
        # its digest ships. Touching what the row carries is what keeps the
        # operator's decision attached to the id the digest will actually
        # deliver. Idempotent either way (``last_seen_at = max(...)``).
        if upserted_group_id is not None:
            _touch_correlation_state(
                session,
                project_id=config.project_id,
                correlation_group_id=upserted_group_id,
                seen_at=anomaly.bucket,
            )
    return len(anomalies)
