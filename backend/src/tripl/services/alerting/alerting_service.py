"""Alert rule simulation — replay a rule over past anomalies without sending."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from tripl.alert_confirmation import HOUR, awaiting_confirmation, notification_bucket
from tripl.alerting_matching import (
    SCOPE_METRIC,
    AlertMatchCandidate,
    as_seen_by_rule,
    rule_matches_anomaly,
    simulate_rule_firings,
)
from tripl.core.bucketing import to_utc
from tripl.metric_monitoring import monitored_metric_criteria
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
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
from tripl.services.alerting.alerting_destinations import draft_rule, get_rule
from tripl.services.alerting.alerting_rendering import render_firings_message
from tripl.services.alerting.candidates import (
    ReplayRows,
    build_alert_scope_names,
    build_event_type_by_event_id,
    load_metric_units,
    load_replay_candidates,
)
from tripl.services.projects.project_links import project_org_slugs
from tripl.services.projects.project_lookup import resolve_project as _get_project

# A replay with more firings than this is flagged noisy, whatever its number of days.
# The value separates one production rule's noisy 30-day replay from the same rule with
# higher delta thresholds. It is not a general calibration: recheck it against more rules.
# ``website/docs/use/alerting.md`` quotes the number.
SIMULATE_NOISY_THRESHOLD = 50
SIMULATE_MAX_DAYS = 90


def _clears_sigma(anomaly: AlertMatchCandidate, sigma_threshold: float) -> bool:
    """Return whether ``anomaly`` clears ``sigma_threshold``.

    Only ``MetricAnomaly`` candidates carry ``z_score``; drift and release
    regression candidates are not sigma-scored and always return True.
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
    """Replay a rule (or unsaved ``draft``) over the last ``days`` without writing.

    Validates ``draft`` via :func:`draft_rule` without saving and returns both
    ``*_used`` and ``*_saved`` thresholds. Counts firings through
    :func:`simulate_rule_firings`, which always models immediate
    ``cooldown_minutes`` even on destinations with ``delivery_schedule_cron``
    (where live dispatch disables cooldown and deduplicates per cron window);
    ``matched_before_cooldown`` uses the shared matcher unaffected by either.
    """
    from datetime import UTC, timedelta

    from fastapi import HTTPException
    from sqlalchemy import select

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
                    # Planned-event anomalies never fire, so exclude them from replay.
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
    # ``sigma_threshold_override`` filters candidates before
    # ``anomalies_considered`` because it simulates detection. Raising sigma
    # narrows stored rows; lowering it cannot recover rows never written.
    # Candidates without ``z_score`` (non-metric families) pass through.
    if sigma_threshold_override is not None:
        anomalies = [
            anomaly for anomaly in anomalies if _clears_sigma(anomaly, sigma_threshold_override)
        ]

    anomalies = [as_seen_by_rule(rule, anomaly) for anomaly in anomalies]

    # Event-anchored candidates store NULL ``event_type_id``, so resolve it
    # here (matching ``dispatch._prepare_alert_deliveries``) for ``event_type`` filters.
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

    # Shared with demo seeding so ``percent_delta`` uses
    # ``alert_templates.percent_delta_of`` and ``scope_name`` uses
    # ``trim_scope_name``, matching delivered payloads.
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
    # Read the project's base sigma from ``ProjectAnomalySettings`` (matching
    # ``worker.tasks.metrics.detect._build_anomaly_settings``), falling back to
    # ``DEFAULT_SIGMA_THRESHOLD`` when unset. Individual scopes may still have
    # stricter ``AnomalyScopeOverride`` rows.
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
