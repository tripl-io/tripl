"""Pure, stateless rule-matching helpers shared by live dispatch and simulation.

``worker/tasks/metrics/dispatch.py``, ``worker/tasks/alert_flush.py``, and
``services/alerting/alerting_service.py`` all call :func:`rule_matches_anomaly`
so production and simulator agree on which signals a rule admits.

Rate limiting is not shared: :func:`simulate_rule_firings` models immediate
per-scope cooldown in memory and does not model scheduled digest cadences
(``delivery_schedule_cron``), where live dispatch disables cooldown.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Protocol

from tripl.alert_confirmation import awaiting_confirmation, notification_bucket
from tripl.core.bucketing import to_utc
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_filter import AlertRuleFilter
from tripl.models.domain_enums import MetricScopeType

SCOPE_DISTRIBUTION_DRIFT = MetricScopeType.distribution.value
SCOPE_RELEASE_REGRESSION = MetricScopeType.release_regression.value
SCOPE_METRIC = MetricScopeType.metric.value
SCOPE_VARIABLE_VALUE_DRIFT = MetricScopeType.variable_value_drift.value
# One candidate per late or overdue scan config: ``scope_ref`` is the scan
# config id, so per-config ``AlertRuleState`` gives one cooldown per scan.
SCOPE_SOURCE_FRESHNESS = MetricScopeType.source_freshness.value
# Event lifecycle findings: deprecated event still receiving traffic past
# ``sunset_at`` or silent successor. ``scope_ref`` is ``"<kind>:<event id hex>"``.
SCOPE_LIFECYCLE = MetricScopeType.lifecycle.value
# Property drift: one candidate per open ``property_drifts`` row
# (``alerting_property_drift``). ``scope_ref`` is the row id, which stays stable
# across scans for a ``type_change`` row so cooldown and incident identity hold.
SCOPE_PROPERTY_DRIFT = MetricScopeType.property_drift.value
# Scopes that belong to the PROJECT rather than to a single scan. Their alert
# state, digest buffer row and incident handle carry a NULL scan config, so
# every config's collection converges on one state row, one cooldown clock and
# one incident (``rule_state_closing.scope_partition_id``).
PROJECT_GLOBAL_SCOPE_TYPES: frozenset[str] = frozenset(
    {SCOPE_METRIC, SCOPE_LIFECYCLE, SCOPE_PROPERTY_DRIFT, SCOPE_VARIABLE_VALUE_DRIFT}
)


def is_project_global_scope(scope_type: str) -> bool:
    """True for a scope whose alert state lives in the NULL-config partition."""
    return str(scope_type) in PROJECT_GLOBAL_SCOPE_TYPES


class AlertMatchCandidate(Protocol):
    id: uuid.UUID
    # The scan this signal came from, or NULL for a project-global scope
    # (``PROJECT_GLOBAL_SCOPE_TYPES``). Every candidate type must carry it because
    # ``rule_matches_anomaly`` reads it to honour a scan-bound rule.
    scan_config_id: uuid.UUID | None
    scope_type: str
    scope_ref: str
    event_id: uuid.UUID | None
    event_type_id: uuid.UUID | None
    bucket: datetime
    direction: str
    # Float: fractional catalog metrics carry sub-unit actuals.
    actual_count: float
    expected_count: float


@dataclass(frozen=True)
class DriftSighting:
    """One owning scan's own evidence for a drift several scans share."""

    scan_config_id: uuid.UUID
    bucket: datetime
    actual_count: float
    sample_value: str | None


@dataclass
class DriftAlertCandidate:
    """Candidate for every signal family except volume and catalog-metric anomalies.

    Digest flush also rebuilds buffered rows of any family as this type. Each
    family gives ``drift_field``, ``drift_type`` and ``sample_value`` its own
    meaning (see ``alert_templates.drift_statement``).
    """

    id: uuid.UUID
    scan_config_id: uuid.UUID | None
    scope_type: str
    scope_ref: str
    event_id: uuid.UUID | None
    event_type_id: uuid.UUID | None
    bucket: datetime
    direction: str
    actual_count: float
    expected_count: float
    drift_field: str | None
    drift_type: str | None
    sample_value: str | None
    # Start of the window the comparison was measured over. Only release
    # regressions set it (``bucket`` carries the end): their window is the
    # activation-anchored rollout overlap, not the scan's bucket, and a message
    # that quotes an adoption-adjusted expectation has to be able to say which
    # window produced it. Everything else leaves it None and renders unchanged.
    window_from: datetime | None = None
    # A buffered digest line's span (``AlertPendingItem``): the latest run's
    # first and last bucket, the anomalous buckets the window saw and the runs
    # they formed. Only ``alert_flush._rehydrate`` sets them; ``bucket`` and the
    # numbers are then the peak. None everywhere else.
    span_from: datetime | None = None
    span_to: datetime | None = None
    anomalous_buckets: int | None = None
    episodes: int | None = None
    # Owning scan configs for multi-owner scopes (``property_drift`` and
    # ``variable_value_drift``). When set, a scan-bound rule checks membership
    # here instead of ``scan_config_id``.
    owner_scan_config_ids: frozenset[uuid.UUID] | None = None
    # What each owning scan saw, for the family that stores it (``variable_value_drift``).
    sightings: tuple[DriftSighting, ...] = ()


# Same shape, distinct domain names kept for call-site readability.
SchemaDriftAlertCandidate = DriftAlertCandidate
DistributionDriftAlertCandidate = DriftAlertCandidate


def as_seen_by_rule(rule: AlertRule, anomaly: AlertMatchCandidate) -> AlertMatchCandidate:
    """``anomaly`` with only the evidence of the scan ``rule`` is bound to.

    Several scans can share one drift. A bound rule must quote its own scan's values, and
    be due again only when that scan sees them again. Call before matching.
    """
    if rule.scan_config_id is None or not isinstance(anomaly, DriftAlertCandidate):
        return anomaly
    for sighting in anomaly.sightings:
        if sighting.scan_config_id == rule.scan_config_id:
            return replace(
                anomaly,
                bucket=sighting.bucket,
                actual_count=sighting.actual_count,
                sample_value=sighting.sample_value,
            )
    return anomaly


def distribution_drift_scope_ref(owner_id: uuid.UUID, field_name: str) -> str:
    field_hash = hashlib.sha1(field_name.encode("utf-8")).hexdigest()[:12]
    return f"{owner_id.hex}:{field_hash}"


def filter_matches_anomaly(
    filter_row: AlertRuleFilter,
    anomaly: AlertMatchCandidate,
    *,
    event_type_by_event_id: Mapping[uuid.UUID, uuid.UUID] | None = None,
) -> bool:
    """Return whether one rule filter admits ``anomaly``.

    Event-anchored candidates store NULL ``event_type_id`` to stay out of
    event-type queries. Callers (dispatch, alert flush, simulation) must pass
    ``event_type_by_event_id`` or ``actual is None`` bypasses ``event_type`` filters.
    """
    if filter_row.field == "event_type":
        event_type_id = anomaly.event_type_id
        if event_type_id is None and anomaly.event_id is not None and event_type_by_event_id:
            event_type_id = event_type_by_event_id.get(anomaly.event_id)
        actual = str(event_type_id) if event_type_id is not None else None
    elif filter_row.field == "event":
        actual = str(anomaly.event_id) if anomaly.event_id is not None else None
    elif filter_row.field == "direction":
        actual = "up" if anomaly.direction == "spike" else "down"
    elif filter_row.field == "metric":
        # A catalog-metric signal's scope_ref IS its MetricDefinition id (see
        # worker/tasks/metrics/detect.py); no other scope names a metric.
        actual = anomaly.scope_ref if anomaly.scope_type == SCOPE_METRIC else None
    else:
        return True

    # A genuinely event-less signal (the project-total / event-type rollups, a
    # catalog metric) carries no such field at all and still passes through —
    # and, symmetrically, a volume or drift signal passes a ``metric`` filter.
    if actual is None:
        return True

    values = set(filter_row.values or [])
    if filter_row.operator in ("eq", "in"):
        return actual in values
    if filter_row.operator in ("ne", "not_in"):
        return actual not in values
    return True


def rule_matches_anomaly(  # noqa: C901
    rule: AlertRule,
    anomaly: AlertMatchCandidate,
    *,
    min_percent_delta_override: float | None = None,
    min_expected_count_override: float | None = None,
    event_type_by_event_id: Mapping[uuid.UUID, uuid.UUID] | None = None,
) -> bool:
    """Return whether ``rule`` matches ``anomaly``.

    Threshold overrides exist for in-UI simulation without mutating a live rule;
    live paths leave them ``None``. Production callers must pass
    ``event_type_by_event_id`` (see :func:`filter_matches_anomaly`).
    """
    # The scan gate lives here so the project-wide simulator matches per-scan
    # dispatch. NULL on the rule means the whole project. ``metric`` and
    # ``lifecycle`` candidates carry a NULL scan; ``property_drift`` and
    # ``variable_value_drift`` carry ``owner_scan_config_ids`` for their
    # multi-scan join tables. A scan-bound rule rejects ``metric`` on purpose;
    # ``lifecycle`` is exempt because a finding belongs to an event.
    if rule.scan_config_id is not None and anomaly.scope_type != SCOPE_LIFECYCLE:
        owners = getattr(anomaly, "owner_scan_config_ids", None)
        if owners is not None:
            if rule.scan_config_id not in owners:
                return False
        elif anomaly.scan_config_id != rule.scan_config_id:
            return False

    # Scope gates.
    if anomaly.scope_type == MetricScopeType.project_total.value and not rule.include_project_total:
        return False
    if anomaly.scope_type == MetricScopeType.event_type.value and not rule.include_event_types:
        return False
    if anomaly.scope_type == MetricScopeType.event.value and not rule.include_events:
        return False
    if anomaly.scope_type == MetricScopeType.schema.value and not rule.include_schema_drifts:
        return False
    if anomaly.scope_type == SCOPE_DISTRIBUTION_DRIFT and not rule.include_distribution_drifts:
        return False
    if anomaly.scope_type == SCOPE_RELEASE_REGRESSION and not rule.include_release_regressions:
        return False
    if anomaly.scope_type == SCOPE_VARIABLE_VALUE_DRIFT and not rule.include_variable_value_drifts:
        return False
    if anomaly.scope_type == SCOPE_PROPERTY_DRIFT and not rule.include_property_drifts:
        return False
    # "Data is late" alerts are opt-in like the drift families.
    if anomaly.scope_type == SCOPE_SOURCE_FRESHNESS and not rule.include_source_freshness:
        return False
    # Lifecycle findings are opt-in too, and they bypass the direction and
    # numeric gates below: a sunset overdue is "volume that should be zero" and
    # a silent successor is "zero that should be volume" — neither is a spike
    # or a drop against a baseline a threshold could be measured on, and a
    # rule that asked for lifecycle findings asked for all of them.
    if anomaly.scope_type == SCOPE_LIFECYCLE:
        if not rule.include_lifecycle:
            return False
        return all(
            filter_matches_anomaly(
                filter_row, anomaly, event_type_by_event_id=event_type_by_event_id
            )
            for filter_row in rule.filters
        )
    # Catalog metric anomalies are opt-in (SAFE OFF): a rule must explicitly
    # subscribe via include_metrics. They flow through the numeric-threshold
    # branch below (actual/expected counts), like the volume scopes.
    if anomaly.scope_type == SCOPE_METRIC and not rule.include_metrics:
        return False

    if anomaly.scope_type in {
        MetricScopeType.schema.value,
        SCOPE_DISTRIBUTION_DRIFT,
        SCOPE_RELEASE_REGRESSION,
        SCOPE_VARIABLE_VALUE_DRIFT,
        SCOPE_PROPERTY_DRIFT,
        # Lag hours against the allowed hours, not a count against a baseline:
        # the volume thresholds (min_expected_count, min_percent_delta) are
        # about counts and would silently gate a delay on its hour figures.
        SCOPE_SOURCE_FRESHNESS,
    }:
        # Ahead of the direction gates on purpose. These kinds store a fixed
        # direction only because the column is NOT NULL. Gating them on Spikes or
        # Drops would silently drop a family the rule opted into.
        return all(
            filter_matches_anomaly(
                filter_row, anomaly, event_type_by_event_id=event_type_by_event_id
            )
            for filter_row in rule.filters
        )

    # Direction gates.
    if anomaly.direction == "spike" and not rule.notify_on_spike:
        return False
    if anomaly.direction == "drop" and not rule.notify_on_drop:
        return False

    # Numeric thresholds. The effective values, so a replay can ask a what-if
    # without the rule being edited underneath a live channel.
    min_expected_count = (
        rule.min_expected_count
        if min_expected_count_override is None
        else min_expected_count_override
    )
    min_percent_delta = (
        rule.min_percent_delta if min_percent_delta_override is None else min_percent_delta_override
    )
    # Magnitude, not sign: a catalog metric may sit below zero and the rule's
    # floor is never negative, so a signed comparison would reject it.
    if abs(anomaly.expected_count) < min_expected_count:
        return False
    absolute_delta = abs(anomaly.actual_count - anomaly.expected_count)
    if absolute_delta < rule.min_absolute_delta:
        return False
    # Zero baseline skips the percent gate (requiring only ``absolute_delta > 0``)
    # so resuming or first-time events are not silenced. Do not floor the divisor
    # at 1 because fractional catalog metrics sit below 1. Divide by ``abs`` so
    # negative catalog metrics still face the percent gate.
    if anomaly.expected_count != 0:
        if absolute_delta / abs(anomaly.expected_count) * 100 < min_percent_delta:
            return False
    elif absolute_delta <= 0:
        # No baseline and no movement: nothing to report.
        return False

    return all(
        filter_matches_anomaly(filter_row, anomaly, event_type_by_event_id=event_type_by_event_id)
        for filter_row in rule.filters
    )


def rule_covers_event(
    rule: AlertRule,
    *,
    event_id: uuid.UUID,
    event_type_id: uuid.UUID,
) -> bool:
    """Return whether an enabled rule statically covers this event for the catalog.

    Direction and numeric thresholds are ignored because they depend on an anomaly,
    not on the event. ``scan_config_id`` is ignored because a scan-bound rule still
    watches the event, in one scan.
    """
    if not rule.enabled or not rule.include_events:
        return False
    for filter_row in rule.filters:
        if filter_row.field == "event":
            actual = str(event_id)
        elif filter_row.field == "event_type":
            actual = str(event_type_id)
        else:
            continue
        values = set(filter_row.values or [])
        if filter_row.operator in ("eq", "in") and actual not in values:
            return False
        if filter_row.operator in ("ne", "not_in") and actual in values:
            return False
    return True


def simulate_rule_firings(
    rule: AlertRule,
    anomalies: list[AlertMatchCandidate],
    *,
    cooldown_minutes_override: int | None = None,
    min_percent_delta_override: float | None = None,
    min_expected_count_override: float | None = None,
    event_type_by_event_id: Mapping[uuid.UUID, uuid.UUID] | None = None,
) -> list[AlertMatchCandidate]:
    """Replay anomalies in send-time order with in-memory cooldown gating.

    Cooldown keys on ``(scope_type, scope_ref, scan_partition)`` with ``None``
    for project-global scopes (``PROJECT_GLOBAL_SCOPE_TYPES``), matching
    ``AlertRuleState``. Matching runs before cooldown so rejected signals and
    what-if threshold or ``event_type_by_event_id`` misses never burn a slot.

    Always models immediate ``cooldown_minutes``, not ``delivery_schedule_cron``
    cadences (where live dispatch disables cooldown and deduplicates per
    ``(scope, direction)`` per window). Skipping cooldown without window
    deduplication would count every matched bucket as a firing.
    """
    effective_cooldown = (
        cooldown_minutes_override
        if cooldown_minutes_override is not None
        else rule.cooldown_minutes
    )
    cooldown = timedelta(0) if effective_cooldown < 0 else timedelta(minutes=effective_cooldown)

    fired: list[AlertMatchCandidate] = []
    # Third element is the scan partition described above: the candidate's own
    # scan, or None for a project-global scope (``PROJECT_GLOBAL_SCOPE_TYPES``).
    last_fired_at: dict[tuple[str, str, uuid.UUID | None], datetime] = {}

    def send_time(candidate: AlertMatchCandidate) -> datetime:
        return to_utc(
            notification_bucket(candidate) if rule.confirm_hourly_anomalies else candidate.bucket
        )

    for anomaly in sorted(anomalies, key=send_time):
        if rule.confirm_hourly_anomalies and awaiting_confirmation(anomaly):
            continue
        fire_at = send_time(anomaly)
        if not rule_matches_anomaly(
            rule,
            anomaly,
            min_percent_delta_override=min_percent_delta_override,
            min_expected_count_override=min_expected_count_override,
            event_type_by_event_id=event_type_by_event_id,
        ):
            continue
        scan_partition = (
            None if is_project_global_scope(anomaly.scope_type) else anomaly.scan_config_id
        )
        key = (anomaly.scope_type, anomaly.scope_ref, scan_partition)
        last = last_fired_at.get(key)
        if last is not None and fire_at - last < cooldown:
            continue
        fired.append(anomaly)
        last_fired_at[key] = fire_at

    return fired
