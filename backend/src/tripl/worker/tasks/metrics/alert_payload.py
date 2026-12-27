"""Alert payload helpers: attribution lines, destination loader, snapshot.

The live alert dispatch loop lives in `dispatch.py`; these small builders stay
separate because they are also useful to inspect and test independently.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.alert_templates import percent_delta_of, percent_delta_or_none
from tripl.alerting_matching import AlertMatchCandidate
from tripl.core.analyzers.anomaly_detector import (
    SCOPE_EVENT,
    SCOPE_EVENT_TYPE,
    SCOPE_PROJECT_TOTAL,
)
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.scan_config import ScanConfig
from tripl.services.alerting.attribution_text import (
    format_attribution_line,
    load_attributions_for_scopes,
)

logger = logging.getLogger(__name__)

# The scopes the metrics worker stores an attribution for.
_ATTRIBUTION_SCOPES = frozenset({SCOPE_PROJECT_TOTAL, SCOPE_EVENT_TYPE, SCOPE_EVENT})


def _build_attribution_lines(
    session: Session,
    config: ScanConfig | None,
    anomalies: list[AlertMatchCandidate],
) -> dict[tuple[str, str], str]:
    """Map ``(scope_type, scope_ref)`` to its stored attribution one-liner.

    Frozen into ``payload_snapshot`` for auditability. Keyed by scope (not
    candidate id) because digest flushes rebuild candidates from the pending
    buffer. Best-effort: read failures omit lines without failing delivery.
    """
    if config is None:
        return {}
    candidates = [
        anomaly
        for anomaly in anomalies
        if anomaly.scope_type in _ATTRIBUTION_SCOPES and anomaly.scan_config_id == config.id
    ]
    if not candidates:
        return {}
    keys = {(a.scope_type, a.scope_ref, a.bucket): a for a in candidates}
    try:
        with session.no_autoflush:
            rows = load_attributions_for_scopes(session, scan_config_id=config.id, keys=keys)
    except Exception:
        logger.warning("Failed to load anomaly attributions for the snapshot", exc_info=True)
        return {}
    lines: dict[tuple[str, str], str] = {}
    for key, row in rows.items():
        anomaly = keys[key]
        line = format_attribution_line(row, anomaly.direction, bucket=anomaly.bucket)
        if line:
            lines[(anomaly.scope_type, anomaly.scope_ref)] = line
    return lines


def _load_enabled_alert_destinations(
    session: Session,
    project_id: uuid.UUID,
) -> list[AlertDestination]:
    return list(
        session.execute(
            select(AlertDestination)
            .where(
                AlertDestination.project_id == project_id,
                AlertDestination.enabled.is_(True),
            )
            .order_by(AlertDestination.created_at.desc())
        )
        .scalars()
        .unique()
        .all()
    )


def _build_delivery_snapshot(
    config: ScanConfig | None,
    *,
    project_slug: str,
    org_slug: str,
    rule: AlertRule,
    destination: AlertDestination,
    anomalies: list[AlertMatchCandidate],
    scope_names: dict[tuple[str, str], str],
    attribution_lines: Mapping[tuple[str, str], str] | None = None,
) -> dict[str, object]:
    """Freeze what this delivery said, for the audit log and the Inbox.

    ``attribution_lines`` (from ``_build_attribution_lines``) adds each volume
    item's stored "why" one-liner as ``attribution_line``; ``None`` for items
    without one, and for every item when the caller passes nothing.
    """
    items: list[dict[str, object]] = []
    for anomaly in anomalies:
        expected = anomaly.expected_count
        absolute_delta = abs(anomaly.actual_count - expected)
        # Keep ``expected_count`` unrounded so the percent gate, snapshot,
        # typed ``items[]``, and webhook all agree on fractional baselines.
        items.append(
            {
                "scope_type": anomaly.scope_type,
                "scope_ref": anomaly.scope_ref,
                "scope_name": scope_names[(anomaly.scope_type, anomaly.scope_ref)],
                "direction": anomaly.direction,
                "actual_count": anomaly.actual_count,
                "expected_count": expected,
                "absolute_delta": absolute_delta,
                # Emit ``null`` when ``expected_count == 0`` (older frozen
                # snapshots may carry 0.0; readers disambiguate on expected 0).
                # Compute via ``alert_templates.percent_delta_of`` so signed
                # baselines match ``dispatch._create_delivery`` and simulation.
                "percent_delta": percent_delta_or_none(
                    percent_delta_of(anomaly.actual_count, expected),
                    expected,
                ),
                "drift_field": getattr(anomaly, "drift_field", None),
                "drift_type": getattr(anomaly, "drift_type", None),
                "sample_value": getattr(anomaly, "sample_value", None),
                "attribution_line": (attribution_lines or {}).get(
                    (anomaly.scope_type, anomaly.scope_ref)
                ),
            }
        )
    return {
        "project_slug": project_slug,
        # The project slug on its own names a project only inside one organization.
        "org_slug": org_slug,
        "scan_name": config.name if config is not None else None,
        "destination_name": destination.name,
        "rule_name": rule.name,
        "channel": destination.type,
        "matched_count": len(anomalies),
        "items": items,
    }
