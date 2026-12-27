"""Map ``PropertyDrift`` rows to ``DriftAlertCandidate`` for live dispatch and simulation.

- ``drift_field`` is the variable name and ``drift_type`` the ``PropertyDriftKind``.
- ``sample_value``: observed types or changed nested keys for ``type_change``, plus
  "in 3 of 7 scans" when only some disagreed. Other kinds: the share of rows with it.
- ``scope_ref``: stable row id (a ``type_change`` keeps one row across scans).
- ``event_id``: event id, or ``None`` for per-property ``type_change`` (passes event filters).
- ``actual_count`` / ``expected_count``: presence rate and threshold in percent for
  ``missing_required``, presence rate and 0 for ``new_property``, 1 and 0 for ``type_change``.
Drift scopes bypass numeric thresholds, so counts only make the audit row readable.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy.sql.elements import ColumnElement

from tripl.alert_templates import trim_alert_text
from tripl.alerting_matching import (
    SCOPE_PROPERTY_DRIFT,
    DriftAlertCandidate,
)
from tripl.core.drift_activity import active_drift_clauses
from tripl.models.property_drift import PropertyDrift, PropertyDriftKind
from tripl.models.variable import Variable

# A placeholder: a drift has no direction. It is "spike" like the schema, value
# and distribution drifts, so a ``direction`` rule filter treats all four alike.
# The Spikes and Drops toggles do not apply to drifts.
PROPERTY_DRIFT_DIRECTION = "spike"

# Keys an alert names for a nested change; the rest are counted.
_NESTED_NAMED = 3


def active_property_drift_filters(now: datetime) -> list[ColumnElement[bool]]:
    """SQL predicates for active drift rows on properties still included in scans.

    Requires ``Variable`` joined on ``PropertyDrift.variable_id``. Existing
    drift rows outlive setting ``excluded_from_scans``, so filtering here keeps
    excluded properties from paging or counting as open.
    """
    return [
        *active_drift_clauses(PropertyDrift, now),
        Variable.excluded_from_scans.is_(False),
    ]


def _percent(value: object) -> float:
    try:
        return round(float(value) * 100.0, 1)  # type: ignore[arg-type]
    except TypeError, ValueError:
        return 0.0


def _format_percent(value: float) -> str:
    return f"{value:.0f}%" if float(value).is_integer() else f"{value:.1f}%"


def _nested_change_text(change: Mapping[str, Any]) -> str:
    """One nested entry; the property drift list in the UI words it the same way."""
    path = change.get("path") or "(value)"
    kind = change.get("change")
    if kind == "new_key":
        return f"{path} new"
    if kind == "missing_required":
        return f"{path} missing though required"
    expected = change.get("expected_type")
    observed = change.get("observed_type")
    if not expected or not observed:
        return f"{path} changed type"
    return f"{path} {expected}\u2192{observed}"


def _nested_clause(changes: list[Any]) -> str:
    """Name the first few keys that changed: an object property has no one type to quote."""
    shown = [_nested_change_text(c) for c in changes[:_NESTED_NAMED] if isinstance(c, Mapping)]
    clause = "keys changed: " + ", ".join(shown)
    if len(changes) > _NESTED_NAMED:
        clause += f" (+{len(changes) - _NESTED_NAMED} more)"
    return clause


def _scans_suffix(detail: Mapping[str, Any]) -> str:
    """ " in 3 of 7 scans" when the finding comes and goes; nothing when it is steady or unknown."""
    try:
        checked = int(detail.get("scans_checked") or 0)
        disagreed = int(detail.get("scans_disagreed") or 0)
    except TypeError, ValueError:
        return ""
    if 0 < disagreed < checked:
        return f" in {disagreed} of {checked} scans"
    return ""


def _join_types(types: list[str]) -> str:
    """ "string and boolean", "string, boolean and date"."""
    if len(types) < 2:
        return "".join(types)
    return f"{', '.join(types[:-1])} and {types[-1]}"


def _observed_words(detail: Mapping[str, Any]) -> str:
    """The observed types as words, never naming the declared one among them."""
    latest = detail.get("observed_type")
    seen = detail.get("observed_types")
    types = [str(t) for t in seen] if isinstance(seen, list) else []
    if len(types) < 2:
        types = [str(latest)] if latest else []
    others = [t for t in types if t != detail.get("expected_type")]
    if others:
        return _join_types(others)
    # A mixed array is sampled as ``json``: its schema says it is an array.
    schema = detail.get("observed_schema")
    kind = schema.get("type") if isinstance(schema, Mapping) else None
    return str(kind or latest or "?")


def property_drift_sample(kind: str, detail: Mapping[str, Any]) -> str:
    """What the scan saw, as the clause an alert quotes after the property name."""
    if kind == PropertyDriftKind.type_change.value:
        nested = detail.get("nested_changes")
        if isinstance(nested, list) and nested:
            clause = _nested_clause(nested)
        else:
            observed = _observed_words(detail)
            expected = detail.get("expected_type") or "?"
            clause = f"observed {observed}, typed {expected}"
        return clause + _scans_suffix(detail)
    rate = _format_percent(_percent(detail.get("presence_rate")))
    if kind == PropertyDriftKind.missing_required.value:
        threshold = _format_percent(_percent(detail.get("threshold")))
        return f"on {rate} of rows, required on {threshold}"
    return f"on {rate} of rows, not on the event's property list"


def _counts(kind: str, detail: Mapping[str, Any]) -> tuple[float, float]:
    if kind == PropertyDriftKind.type_change.value:
        return 1.0, 0.0
    actual = _percent(detail.get("presence_rate"))
    if kind == PropertyDriftKind.missing_required.value:
        return actual, _percent(detail.get("threshold"))
    return actual, 0.0


def property_drift_candidate(
    drift: PropertyDrift,
    *,
    variable_name: str,
    scan_config_id: uuid.UUID | None,
    owner_scan_config_ids: frozenset[uuid.UUID] | None = None,
) -> DriftAlertCandidate:
    """The candidate one ``PropertyDrift`` row becomes, on either path."""
    kind = str(drift.kind)
    detail = drift.detail or {}
    actual, expected = _counts(kind, detail)
    return DriftAlertCandidate(
        id=drift.id,
        scan_config_id=scan_config_id,
        scope_type=SCOPE_PROPERTY_DRIFT,
        scope_ref=str(drift.id),
        event_id=drift.event_id,
        event_type_id=None,
        bucket=drift.detected_at,
        direction=PROPERTY_DRIFT_DIRECTION,
        actual_count=actual,
        expected_count=expected,
        drift_field=variable_name,
        drift_type=kind,
        sample_value=trim_alert_text(property_drift_sample(kind, detail)),
        owner_scan_config_ids=owner_scan_config_ids,
    )


def property_drift_scope_name(event_name: str | None, variable_name: str) -> str:
    """``"signup.plan"`` for a per-event drift, ``"All events.plan"`` for a type."""
    return f"{event_name or 'All events'}.{variable_name}"
