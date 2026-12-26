"""Alerting service — public API.

Implementation is split across private sibling modules:

* ``_alerting_destinations``  — destinations/rules CRUD, secrets, filters
* ``_alerting_deliveries``    — deliveries listing, inbox, correlation states
* ``_alerting_monitors``      — monitors rollup, rule mute state
* ``_alerting_test_send``     — manual "does this channel work?" probe
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from tripl.alert_confirmation import HOUR, awaiting_confirmation, notification_bucket
from tripl.alerting_matching import (
    SCOPE_METRIC,
    AlertMatchCandidate,
    rule_matches_anomaly,
    simulate_rule_firings,
)
from tripl.core.bucketing import to_utc
from tripl.metric_monitoring import monitored_metric_criteria
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.project_anomaly_settings import (
    DEFAULT_SIGMA_THRESHOLD,
    ProjectAnomalySettings,
)
from tripl.models.scan_config import ScanConfig
from tripl.schemas.alerting import (
    AlertRuleSimulateResponse,
    AlertRuleUpdate,
    SimulatedRuleFiring,
)
from tripl.services._alerting_deliveries import (
    INBOX_LOOKBACK_DAYS,
    INBOX_MAX_SOURCE_ITEMS,
    FalsePositiveScope,
    InboxFilters,
    SignalIncidentRef,
    apply_alert_inbox_action,
    apply_alert_inbox_bulk_action,
    apply_signal_verdict_to_incident,
    count_open_incidents,
    dedupe_correlation_group_ids,
    delivery_to_response,
    get_alert_inbox_group,
    get_delivery,
    incident_refs_for_signals,
    list_alert_inbox,
    list_deliveries,
    retry_delivery,
    tune_false_positive_scopes,
)
from tripl.services._alerting_destinations import (
    clear_rule_states,
    create_destination,
    create_rule,
    delete_destination,
    delete_rule,
    destination_to_response,
    draft_rule,
    get_destination_response,
    get_rule,
    list_destinations,
    rule_to_response,
    update_destination,
    update_rule,
    validate_filters,
)
from tripl.services._alerting_destinations import (
    get_destination_response as get_destination,
)
from tripl.services._alerting_monitors import (
    get_monitor,
    get_monitors_summary,
    mute_monitor,
    unmute_monitor,
)
from tripl.services._alerting_test_send import (
    send_destination_test,
    send_draft_destination_test,
)
from tripl.services.alerting.candidates import (
    ReplayRows,
    build_alert_scope_names,
    build_event_type_by_event_id,
    load_metric_units,
    load_replay_candidates,
)
from tripl.services.alerting_rendering import render_firings_message
from tripl.services.project_links import project_org_slugs
from tripl.services.project_lookup import resolve_project as _get_project

# Rechecked against read-only production replay after per-(rule, scan, scope)
# cooldown counting (2026-09-23). The one live rule produced 331 firings over
# 30 days at its 100% delta threshold; tightening that same rule to 200% and
# 300% produced 41 and 15. A 50-firing badge still separates its noisy current
# configuration from those quieter what-if settings. This is one rule, not a
# population-wide calibration; repeat the check as more rules are deployed.
SIMULATE_NOISY_THRESHOLD = 50
SIMULATE_MAX_DAYS = 90

# Re-export everything the API router accesses via ``alerting_service.<name>``
__all__ = [
    "INBOX_LOOKBACK_DAYS",
    "INBOX_MAX_SOURCE_ITEMS",
    "SIMULATE_MAX_DAYS",
    "SIMULATE_NOISY_THRESHOLD",
    "FalsePositiveScope",
    "SignalIncidentRef",
    "apply_alert_inbox_action",
    "apply_alert_inbox_bulk_action",
    "apply_signal_verdict_to_incident",
    "count_open_incidents",
    "clear_rule_states",
    "create_destination",
    "create_rule",
    "dedupe_correlation_group_ids",
    "incident_refs_for_signals",
    "tune_false_positive_scopes",
    "delete_destination",
    "delete_rule",
    "delivery_to_response",
    "destination_to_response",
    "get_alert_inbox_group",
    "get_delivery",
    "get_destination",
    "get_destination_response",
    "get_monitor",
    "get_monitors_summary",
    "get_rule",
    "InboxFilters",
    "list_alert_inbox",
    "list_deliveries",
    "list_destinations",
    "mute_monitor",
    "retry_delivery",
    "rule_to_response",
    "send_destination_test",
    "send_draft_destination_test",
    "simulate_rule",
    "unmute_monitor",
    "update_destination",
    "update_rule",
    "validate_filters",
]


def _clears_sigma(anomaly: AlertMatchCandidate, sigma_threshold: float) -> bool:
    """Would the detector still have recorded this anomaly at ``sigma_threshold``?

    ``AlertMatchCandidate`` is a Protocol and only the ``MetricAnomaly`` members
    of it carry a ``z_score``. The four dataclass families — schema drift,
    distribution drift, variable-value drift and release regressions — come from
    schema comparisons, PSI, allowed-value lists and release composition shares
    respectively, and not one of them is scored in sigmas at all. Those answer
    True: a detector sensitivity has nothing to say about them, the same way the
    rule's numeric thresholds do not gate them.
    """
    z_score = getattr(anomaly, "z_score", None)
    if z_score is None:
        return True
    return abs(float(z_score)) >= sigma_threshold


async def simulate_rule(
    session: AsyncSession,
    slug: str,
    destination_id: uuid.UUID,
    rule_id: uuid.UUID,
    days: int,
    cooldown_minutes_override: int | None = None,
    min_percent_delta_override: float | None = None,
    min_expected_count_override: float | None = None,
    sigma_threshold_override: float | None = None,
    draft: AlertRuleUpdate | None = None,
) -> AlertRuleSimulateResponse:
    """Replay a rule over the last ``days`` and report what it would have sent.

    ``draft`` is the editor's unsaved PATCH body. When given, the replay runs
    the stored rule with those changes laid over it (``draft_rule``: validated
    as Save validates, never written), so a user can see what an edit would
    have sent before saving it onto a rule that may be live. The
    ``*_saved`` fields still report the stored rule.

    Every override answers a what-if WITHOUT writing anything: the rule under
    test is usually live-routing to a real channel, so "would min_percent_delta
    300 have cut these incidents" must not be asked by saving 300 and waiting.
    Each is reported back as ``*_used`` beside the rule's stored ``*_saved`` value.

    "What it would have sent" is the IMMEDIATE-delivery answer, and for one
    destination class that is not what production does. ``destination`` is loaded
    below for the rendered preview only; the counting is done by
    ``simulate_rule_firings``, which gates every candidate on
    ``cooldown_minutes``, while live switches that gate off for a destination
    carrying a ``delivery_schedule_cron`` and lets the cadence and the digest
    buffer limit it instead (``dispatch.dispatch_candidates_for_rule``,
    ``_buffer_pending_items``). For such a destination ``firings``, ``noisy`` and
    ``rendered_message`` describe a limiter production does not apply — see
    ``simulate_rule_firings`` for which way the count is off and for why
    mirroring the live gate alone would make it worse rather than better. The
    number on this response that no limiter touches either way is
    ``matched_before_cooldown``, computed straight from the shared matcher; the
    replay dialog already shows it as "Matched N before cooldown".
    """
    from datetime import UTC, timedelta

    from fastapi import HTTPException
    from sqlalchemy import select

    from tripl.models.metric_definition import MetricDefinition

    if days <= 0 or days > SIMULATE_MAX_DAYS:
        raise HTTPException(
            status_code=422,
            detail=f"days must be between 1 and {SIMULATE_MAX_DAYS}",
        )
    if cooldown_minutes_override is not None and cooldown_minutes_override < 0:
        raise HTTPException(
            status_code=422,
            detail="cooldown_minutes_override must be >= 0",
        )
    if min_percent_delta_override is not None and min_percent_delta_override < 0:
        raise HTTPException(
            status_code=422,
            detail="min_percent_delta_override must be >= 0",
        )
    if min_expected_count_override is not None and min_expected_count_override < 0:
        raise HTTPException(
            status_code=422,
            detail="min_expected_count_override must be >= 0",
        )
    # Strictly positive, unlike the two rule thresholds: sigma divides the gap by
    # the spread, so 0 is not "no filter", it is "everything is infinitely far
    # out" — the detector itself never scores against it.
    if sigma_threshold_override is not None and sigma_threshold_override <= 0:
        raise HTTPException(
            status_code=422,
            detail="sigma_threshold_override must be > 0",
        )

    project = await _get_project(session, slug)
    destination, rule = await get_rule(
        session,
        project_id=project.id,
        destination_id=destination_id,
        rule_id=rule_id,
    )
    saved_rule = rule
    if draft is not None:
        rule = await draft_rule(
            session, project=project, destination=destination, rule=saved_rule, data=draft
        )

    window_to = datetime.now(UTC)
    window_from = window_to - timedelta(days=days)

    # A previous-hour hit can first become eligible inside the replay window.
    load_from = window_from - HOUR if rule.confirm_hourly_anomalies else window_from
    metric_anomalies = list(
        (
            await session.execute(
                select(MetricAnomaly)
                .join(ScanConfig, ScanConfig.id == MetricAnomaly.scan_config_id)
                .where(
                    ScanConfig.project_id == project.id,
                    MetricAnomaly.bucket >= load_from,
                    MetricAnomaly.bucket < window_to,
                    # A planned event's anomalies never fire (F18), so the
                    # replay does not count them either.
                    MetricAnomaly.planned_event_id.is_(None),
                )
                .order_by(MetricAnomaly.bucket)
            )
        )
        .scalars()
        .all()
    )
    # Catalog metric anomalies are project-global (scope_type='metric', NULL
    # scan_config_id), so the scan-config inner join above drops them. Load them
    # separately, scoped to the project via their MetricDefinition — mirroring the
    # live detect/signals path (MetricDefinition.project_id) — then merge, keeping
    # the combined list ordered by bucket for the cooldown replay.
    project_metric_scope_refs = [
        str(metric_id)
        for metric_id in (
            await session.execute(
                select(MetricDefinition.id).where(
                    MetricDefinition.project_id == project.id, *monitored_metric_criteria()
                )
            )
        ).scalars()
    ]
    if project_metric_scope_refs:
        global_metric_anomalies = list(
            (
                await session.execute(
                    select(MetricAnomaly)
                    .where(
                        MetricAnomaly.scan_config_id.is_(None),
                        MetricAnomaly.scope_type == SCOPE_METRIC,
                        MetricAnomaly.scope_ref.in_(project_metric_scope_refs),
                        MetricAnomaly.bucket >= load_from,
                        MetricAnomaly.bucket < window_to,
                        MetricAnomaly.planned_event_id.is_(None),
                    )
                    .order_by(MetricAnomaly.bucket)
                )
            )
            .scalars()
            .all()
        )
        if global_metric_anomalies:
            metric_anomalies = sorted(
                [*metric_anomalies, *global_metric_anomalies],
                key=lambda anomaly: anomaly.bucket,
            )
    other_candidates = await session.run_sync(
        load_replay_candidates,
        ReplayRows(
            project_id=project.id,
            window_from=window_from,
            window_to=window_to,
            now=window_to,
        ),
    )
    # The per-family toggles are gated inside ``rule_matches_anomaly``. The one
    # dispatch source not replayed is ``source_freshness``: nothing records what
    # the lag was at a past instant, and today's columns would report the current
    # delay at every bucket of the window.
    anomalies: list[AlertMatchCandidate] = [
        *(
            a
            for a in metric_anomalies
            if not rule.confirm_hourly_anomalies
            or (
                not awaiting_confirmation(a)
                and window_from <= to_utc(notification_bucket(a)) < window_to
            )
        ),
        *other_candidates,
    ]
    # A sigma what-if is a question about DETECTION, not about the rule, so it is
    # applied to the candidate list itself: in the world being simulated those
    # anomalies were never recorded, so they have to be missing from
    # ``anomalies_considered`` as well, not merely from the firings.
    #
    # It can only narrow. The detector writes a row when |z| clears its own
    # threshold, so raising the bar re-reads rows that exist on disk, while
    # lowering it asks about rows nobody ever wrote and there is nothing to bring
    # back — see the docstring on ``AlertRuleSimulateResponse``. Candidates with
    # no z-score (every non-metric family) pass through untouched, exactly as
    # they bypass the rule's numeric thresholds.
    if sigma_threshold_override is not None:
        anomalies = [
            anomaly for anomaly in anomalies if _clears_sigma(anomaly, sigma_threshold_override)
        ]

    # Event-anchored candidates (event scope, and the drift/regression families
    # once they are loaded here) store a NULL ``event_type_id`` on purpose, so an
    # ``event_type`` filter can only narrow them through this lookup. Built with
    # the same predicate the live path uses in
    # ``dispatch._prepare_alert_deliveries`` — the replay and the pipeline have to
    # answer the same question, which is the whole point of
    # ``tripl.alerting_matching``.
    event_type_by_event_id = await session.run_sync(build_event_type_by_event_id, anomalies)

    matched_before_cooldown = sum(
        1
        for anomaly in anomalies
        if rule_matches_anomaly(
            rule,
            anomaly,
            min_percent_delta_override=min_percent_delta_override,
            min_expected_count_override=min_expected_count_override,
            event_type_by_event_id=event_type_by_event_id,
        )
    )
    fired = simulate_rule_firings(
        rule,
        anomalies,
        cooldown_minutes_override=cooldown_minutes_override,
        min_percent_delta_override=min_percent_delta_override,
        min_expected_count_override=min_expected_count_override,
        event_type_by_event_id=event_type_by_event_id,
    )

    scope_names = await session.run_sync(build_alert_scope_names, fired)
    metric_units = await session.run_sync(
        load_metric_units,
        [anomaly.scope_ref for anomaly in fired if anomaly.scope_type == SCOPE_METRIC],
    )

    # Every field is read off the candidate by ``SimulatedRuleFiring.from_candidate``,
    # the constructor the demo seeder shares, so the replay and the demo cannot
    # disagree about a firing's shape. It also owns the two
    # guarantees this loop used to spell out: the delta goes through the SHARED
    # ``alert_templates.percent_delta_of`` (the simulator reporting 0.0% where
    # dispatch reported 200% for the same signed catalog metric was a past bug),
    # and the name is trimmed with ``trim_scope_name`` the way
    # ``alert_payload`` trims it before the 255-character column, so the preview
    # shows the label the send actually delivers.
    firings: list[SimulatedRuleFiring] = [
        SimulatedRuleFiring.from_candidate(
            anomaly,
            scope_name=scope_names[(anomaly.scope_type, anomaly.scope_ref)],
        )
        for anomaly in fired
    ]

    rendered_items, rendered_message = render_firings_message(
        rule,
        firings,
        destination=destination,
        project=project,
        metric_units=metric_units,
        org_slug=(await project_org_slugs(session, [project.id])).get(project.id, ""),
    )
    for firing, rendered_item in zip(firings, rendered_items, strict=True):
        firing.rendered_item = rendered_item or None

    effective_cooldown = (
        cooldown_minutes_override
        if cooldown_minutes_override is not None
        else rule.cooldown_minutes
    )
    # The detector threshold this replay is measured against, read from the one
    # place the detector itself reads it: the PROJECT's Detection settings.
    # This used to quote ``ScanConfig.sigma_threshold`` — a
    # per-scan copy of the same number that nothing scores against and no API
    # writes. ``worker.tasks.metrics.detect`` builds its
    # ``AnomalyDetectionSettings`` from ``ProjectAnomalySettings`` alone
    # (``_build_anomaly_settings``), so an operator who raised sigma to 5.0 in
    # Detection settings — as anomaly-detection.md recommends for cutting noise —
    # was shown the stale 4.0 the column still held, and every what-if typed into
    # this dialog was then reasoned about against a threshold nothing detects
    # with: an "override" of 4.5 looked stricter and dropped nothing, because
    # every stored row had already cleared 5.0.
    #
    # ``DEFAULT_SIGMA_THRESHOLD`` when there is no settings row, the same
    # fallback the false-positive ratchet already uses for the same value
    # (``_alerting_deliveries``). The row is created lazily by the Detection
    # settings endpoint, and detect.py treats its absence as "detection off,
    # purge everything", so a project in that state has no anomalies to replay
    # anyway — the default is what the row would be born holding.
    #
    # Per-scope ``AnomalyScopeOverride`` rows can still raise the effective
    # threshold ABOVE this for individual scopes. This is the project-wide base,
    # which is the only thing a single number in the dialog can honestly be.
    settings_sigma = await session.scalar(
        select(ProjectAnomalySettings.sigma_threshold).where(
            ProjectAnomalySettings.project_id == project.id
        )
    )
    sigma_threshold_saved = (
        DEFAULT_SIGMA_THRESHOLD if settings_sigma is None else float(settings_sigma)
    )

    return AlertRuleSimulateResponse(
        rule_id=rule.id,
        rule_name=rule.name,
        days=days,
        window_from=window_from,
        window_to=window_to,
        anomalies_considered=len(anomalies),
        matched_before_cooldown=matched_before_cooldown,
        firings=firings,
        noisy=len(firings) > SIMULATE_NOISY_THRESHOLD,
        cooldown_minutes_used=effective_cooldown,
        cooldown_minutes_saved=saved_rule.cooldown_minutes,
        min_percent_delta_used=(
            rule.min_percent_delta
            if min_percent_delta_override is None
            else min_percent_delta_override
        ),
        min_percent_delta_saved=saved_rule.min_percent_delta,
        min_expected_count_used=(
            rule.min_expected_count
            if min_expected_count_override is None
            else min_expected_count_override
        ),
        min_expected_count_saved=saved_rule.min_expected_count,
        sigma_threshold_used=(
            sigma_threshold_saved if sigma_threshold_override is None else sigma_threshold_override
        ),
        sigma_threshold_saved=sigma_threshold_saved,
        rendered_message=rendered_message or None,
    )
