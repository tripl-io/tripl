"""Read and format stored ``MetricAnomalyAttribution`` rows for alert messages.

Shares ``core.analyzers.attribution.attribution_headline`` and ``release_line``
with the drilldown API so alerts and the Why panel report identical numbers.
:func:`format_attribution_line` returns ``""`` for a payload it cannot read. The
loaders and :func:`attribution_line_for_scope` can raise, so an alert send must
catch their errors: attribution must never stop a delivery.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.core.analyzers.attribution import attribution_headline, release_line
from tripl.core.bucketing import to_utc
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_anomaly_attribution import MetricAnomalyAttribution

logger = logging.getLogger(__name__)

ScopeKey = tuple[str, str, datetime]


def _field(source: object, name: str) -> Any:
    if source is None:
        return None
    if isinstance(source, Mapping):
        return source.get(name)
    return getattr(source, name, None)


def format_attribution_line(
    attribution: object,
    direction: str | None = None,
    *,
    bucket: datetime | None = None,
) -> str:
    """Format an unescaped one-line attribution summary, or ``""``.

    Joins ``attribution_headline`` and (when ``bucket`` is provided)
    ``release_line`` from ``core.analyzers.attribution``. Caller escapes the
    result for its message format.
    """
    if attribution is None:
        return ""
    payload = {
        "delta": _field(attribution, "delta"),
        "columns": _field(attribution, "columns") or [],
        "release": _field(attribution, "release"),
    }
    try:
        parts = [attribution_headline(payload, direction)]
        if bucket is not None:
            parts.append(release_line(payload, anomaly_bucket=bucket, direction=direction))
    except TypeError, ValueError, ArithmeticError:
        logger.warning("Unreadable stored attribution", exc_info=True)
        return ""
    return "; ".join(part for part in parts if part)


def load_attributions(
    session: Session, anomaly_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, MetricAnomalyAttribution]:
    """Return stored attribution rows keyed by ``anomaly_id``."""
    ids = {anomaly_id for anomaly_id in anomaly_ids if anomaly_id is not None}
    if not ids:
        return {}
    model = MetricAnomalyAttribution
    return {
        row.anomaly_id: row
        for row in session.execute(select(model).where(model.anomaly_id.in_(ids))).scalars()
    }


def load_attributions_for_scopes(
    session: Session,
    *,
    scan_config_id: uuid.UUID,
    keys: Iterable[ScopeKey],
) -> dict[ScopeKey, MetricAnomalyAttribution]:
    """Attribution rows for ``(scope_type, scope_ref, bucket)`` keys of one scan.

    Alert items do not carry the anomaly id, but ``metric_anomalies`` is unique
    on ``(scan_config_id, scope_type, scope_ref, bucket)``, which is exactly
    what an item does carry — so the join is by that key.
    """
    wanted = set(keys)
    if not wanted:
        return {}
    model = MetricAnomalyAttribution
    refs = {scope_ref for _, scope_ref, _ in wanted}
    buckets = {bucket for _, _, bucket in wanted}
    rows = session.execute(
        select(MetricAnomaly.scope_type, MetricAnomaly.scope_ref, MetricAnomaly.bucket, model)
        .join(model, model.anomaly_id == MetricAnomaly.id)
        .where(
            MetricAnomaly.scan_config_id == scan_config_id,
            MetricAnomaly.scope_ref.in_(refs),
            MetricAnomaly.bucket.in_(buckets),
        )
    ).all()
    found: dict[ScopeKey, MetricAnomalyAttribution] = {}
    normalized = {(t, r, to_utc(b)): (t, r, b) for t, r, b in wanted}
    for scope_type, scope_ref, bucket, row in rows:
        original = normalized.get((scope_type, scope_ref, to_utc(bucket)))
        if original is not None:
            found[original] = row
    return found


def attribution_line_for_scope(
    session: Session,
    *,
    scan_config_id: uuid.UUID,
    scope_type: str,
    scope_ref: str,
    bucket: datetime,
    direction: str | None,
) -> str:
    """One item's one-liner, or ``""`` when nothing is stored for it."""
    key = (scope_type, scope_ref, bucket)
    row = load_attributions_for_scopes(session, scan_config_id=scan_config_id, keys=[key]).get(key)
    return format_attribution_line(row, direction, bucket=bucket)
