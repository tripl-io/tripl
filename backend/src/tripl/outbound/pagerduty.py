"""PagerDuty (Events API v2) event bodies, and the call that sends one.

PagerDuty holds an open INCIDENT that pages someone until it is resolved, so
every body names one by its ``dedup_key``, derived from the incident handle
tripl already has (``AlertDeliveryItem.correlation_group_id``): deliveries of
the same ongoing incident update one PagerDuty incident, and the resolve
(``worker.tasks.alerts_pagerduty``) can name it. The keys a delivery triggered
and resolved are kept in its ``payload_snapshot``.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from tripl.alert_templates import alert_scope_label, scope_has_direction
from tripl.alerting_validation import DEFAULT_PAGERDUTY_SEVERITY, PAGERDUTY_SEVERITIES
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.project import Project
from tripl.outbound import http

# Fixed, never user input: the routing key is what selects the PagerDuty
# service, so there is no URL to configure and nothing here to SSRF-check.
PAGERDUTY_EVENTS_URL = "https://events.pagerduty.com/v2/enqueue"
# The Events API v2 caps ``payload.summary`` at 1024 characters and rejects the
# event outright above it, so the summary is cut rather than the event lost.
PAGERDUTY_SUMMARY_MAX_CHARS = 1024
PAGERDUTY_SOURCE = "tripl"
# The only success answer the Events API gives for an accepted event.
PAGERDUTY_ACCEPTED_STATUS = 202

DEDUP_KEYS_SNAPSHOT_KEY = "pagerduty_dedup_keys"
RESOLVED_KEYS_SNAPSHOT_KEY = "pagerduty_resolved_keys"


def pagerduty_dedup_key(correlation_group_id: uuid.UUID) -> str:
    """The dedup key for one tripl incident; the resolve rebuilds it from the id."""
    return f"tripl-{correlation_group_id}"


def _delivery_dedup_key(delivery_id: uuid.UUID) -> str:
    # Items with no incident handle (rows from before incidents were recorded)
    # still need a key, and the delivery is the only identity they have. Such a
    # key is never resolved automatically: no inbox card or closing state names it.
    return f"tripl-delivery-{delivery_id}"


def severity_of(destination: AlertDestination) -> str:
    severity = (destination.pagerduty_severity or "").lower()
    return severity if severity in PAGERDUTY_SEVERITIES else DEFAULT_PAGERDUTY_SEVERITY


def first_app_link(items: Sequence[AlertDeliveryItem]) -> str | None:
    """The first absolute app URL any item carries — the incident card, usually.

    Relative or empty on an instance with no ``APP_BASE_URL``, and then there
    is nothing a PagerDuty link or a Teams button could open.
    """
    for item in items:
        for candidate in (item.details_path, item.monitoring_path):
            if candidate and candidate.startswith(("https://", "http://")):
                return candidate
    return None


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _group_summary(
    *,
    project: Project | None,
    rule: AlertRule,
    items: Sequence[AlertDeliveryItem],
    matched_count: int,
) -> str:
    prefix = project.name if project else "tripl"
    if len(items) == 1:
        item = items[0]
        # A drift went neither way, so its kind names it rather than the
        # "spike" its row carries for the rule's Spikes toggle.
        what = (
            f"{item.scope_name} {item.direction}"
            if scope_has_direction(item.scope_type)
            else f"{alert_scope_label(item.scope_type)} {item.scope_name}"
        )
        if item.drift_field:
            what = f"{what} ({item.drift_field})"
        return _truncate(f"[{prefix}] {rule.name}: {what}", PAGERDUTY_SUMMARY_MAX_CHARS)
    count = len(items) or matched_count
    return _truncate(f"[{prefix}] {rule.name} — {count} alert(s)", PAGERDUTY_SUMMARY_MAX_CHARS)


def build_trigger_events(
    delivery: AlertDelivery,
    *,
    destination: AlertDestination,
    rule: AlertRule,
    project: Project | None,
    routing_key: str,
    structured_payload: dict[str, object],
) -> list[tuple[str, dict[str, object]]]:
    """Return ``(dedup_key, event_body)`` for each distinct incident in the delivery.

    Each incident gets its own event: folding several into one dedup key would
    resolve still-firing scopes when the first closes. ``custom_details`` holds
    the structured webhook body narrowed to that incident's items.
    """
    groups: dict[str, list[AlertDeliveryItem]] = {}
    for item in delivery.items:
        key = (
            pagerduty_dedup_key(item.correlation_group_id)
            if item.correlation_group_id is not None
            else _delivery_dedup_key(delivery.id)
        )
        groups.setdefault(key, []).append(item)
    if not groups:
        # A delivery with no items (matched_count without rows) still pages:
        # the rendered message says what fired, and silence would hide it.
        groups[_delivery_dedup_key(delivery.id)] = []

    all_items = structured_payload.get("items")
    events: list[tuple[str, dict[str, object]]] = []
    for dedup_key, items in groups.items():
        item_ids = {item.id for item in items}
        details = dict(structured_payload)
        if isinstance(all_items, list) and items:
            # The structured items are built in ``delivery.items`` order, so the
            # positions line up with the ORM rows they came from.
            details["items"] = [
                payload
                for payload, item in zip(all_items, delivery.items, strict=False)
                if item.id in item_ids
            ]
            details["matched_count"] = len(items)
        body: dict[str, object] = {
            "routing_key": routing_key,
            "event_action": "trigger",
            "dedup_key": dedup_key,
            "payload": {
                "summary": _group_summary(
                    project=project,
                    rule=rule,
                    items=items,
                    matched_count=delivery.matched_count,
                ),
                "source": PAGERDUTY_SOURCE,
                "severity": severity_of(destination),
                "component": (project.slug or project.name) if project else PAGERDUTY_SOURCE,
                "custom_details": details,
            },
        }
        link = first_app_link(items)
        if link:
            body["links"] = [{"href": link, "text": "Open in tripl"}]
        events.append((dedup_key, body))
    return events


def resolve_event(*, routing_key: str, dedup_key: str) -> dict[str, object]:
    return {"routing_key": routing_key, "event_action": "resolve", "dedup_key": dedup_key}


def build_test_trigger_and_resolve(
    *, summary: str, component: str, message: str
) -> list[dict[str, object]]:
    """Build a test trigger (``info`` severity) and immediate resolve pair.

    Uses ``info`` severity so urgency rules avoid paging on-call, and a fresh
    dedup key so tests never collide with real incidents. ``routing_key`` is
    omitted; :func:`plain.send_plain_message` injects it.
    """
    dedup_key = f"tripl-test-{uuid.uuid4()}"
    trigger: dict[str, object] = {
        "event_action": "trigger",
        "dedup_key": dedup_key,
        "payload": {
            "summary": _truncate(summary, PAGERDUTY_SUMMARY_MAX_CHARS),
            "source": PAGERDUTY_SOURCE,
            "severity": "info",
            "component": component,
            "custom_details": {"event": "tripl.destination_test", "message": message},
        },
    }
    return [trigger, {"event_action": "resolve", "dedup_key": dedup_key}]


def send_pagerduty_event(body: dict[str, object], *, routing_key: str) -> None:
    """POST one PagerDuty event; requires HTTP 202 and scrubs ``routing_key``.

    ``routing_key`` sits in the request body, so PagerDuty 400 responses could
    echo it into ``alert_deliveries.error_message`` (which the API returns).
    Scrubbing it from error text prevents credential leakage.
    """
    try:
        status, _response = http.post_json_with_status(PAGERDUTY_EVENTS_URL, body)
    except ValueError as exc:
        raise ValueError(str(exc).replace(routing_key, "[routing key]")) from exc
    if status != PAGERDUTY_ACCEPTED_STATUS:
        raise ValueError(
            f"PagerDuty answered HTTP {status} instead of 202; the event was not accepted"
        )


def recorded_keys(snapshot: object, key: str) -> list[str]:
    if not isinstance(snapshot, dict):
        return []
    value = snapshot.get(key)
    return [entry for entry in value if isinstance(entry, str)] if isinstance(value, list) else []
