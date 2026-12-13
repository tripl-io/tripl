"""Monitors, anomaly signals, alert deliveries and reconciliation health."""

from __future__ import annotations

from tripl_cli.api.request import ApiRequest

MONITORS_SUMMARY = "/projects/{slug}/monitors-summary"
SIGNALS = "/projects/{slug}/anomalies/signals"
ALERT_DELIVERIES = "/projects/{slug}/alert-deliveries"
COVERAGE = "/projects/{slug}/reconciliation/coverage"
DEAD_EVENTS = "/projects/{slug}/reconciliation/dead-events"
SHADOW_EVENTS = "/projects/{slug}/reconciliation/shadow-events"
VERDICT_SUMMARY = "/projects/{slug}/signals/verdict-summary"
LABELLED_SIGNALS = "/projects/{slug}/signals/verdicts"

# The bounds the two verdict routes enforce; ``test_contract`` reads them back
# out of ``backend/openapi.json``.
VERDICT_DAYS_DEFAULT = 30
VERDICT_DAYS_MAX = 365
LABELLED_LIMIT_DEFAULT = 50
LABELLED_LIMIT_MAX = 200
VERDICT_KINDS: tuple[str, ...] = ("expected", "tracking_bug", "false_positive", "real_issue")
# The columns of one labelled-signal row, in the order the API declares them.
# The CSV export writes exactly these, so a column is a fact of the route.
LABELLED_SIGNAL_FIELDS: tuple[str, ...] = (
    "id",
    "scan_config_id",
    "scope_type",
    "scope_ref",
    "scope_name",
    "bucket",
    "direction",
    "actual_value",
    "expected_value",
    "z_score",
    "verdict",
    "expected_reason",
    "decided_at",
)

ENDPOINTS: tuple[tuple[str, str], ...] = (
    ("get", MONITORS_SUMMARY),
    ("get", SIGNALS),
    ("get", ALERT_DELIVERIES),
    ("get", COVERAGE),
    ("get", DEAD_EVENTS),
    ("get", SHADOW_EVENTS),
    ("get", VERDICT_SUMMARY),
    ("get", LABELLED_SIGNALS),
)


def get_monitors_summary(slug: str) -> ApiRequest:
    return ApiRequest("GET", MONITORS_SUMMARY.format(slug=slug))


def list_signals(slug: str, *, expanded: bool | None = None) -> ApiRequest:
    """Anomaly signals. ``expanded=True`` is load-bearing for ``tripl watch``.

    The collapsed list appends SCOPE_EVENT only ``if event_ids or expanded``, so
    an incident made purely of event-scope anomalies would be dropped — precisely
    the incident a follow mode would be running for. The MCP's own summary tool
    leaves it unset deliberately; that is a context-budget choice, not an
    oversight, and the parameter is optional so both spellings stay honest.
    """
    return ApiRequest("GET", SIGNALS.format(slug=slug), params={"expanded": expanded})


def list_alert_deliveries(
    slug: str, *, status: str | None = None, limit: int | None = None
) -> ApiRequest:
    """Answers ``{items, total}``."""
    return ApiRequest(
        "GET", ALERT_DELIVERIES.format(slug=slug), params={"status": status, "limit": limit}
    )


def get_coverage(slug: str, *, days: int | None = None) -> ApiRequest:
    return ApiRequest("GET", COVERAGE.format(slug=slug), params={"days": days})


def list_dead_events(slug: str) -> ApiRequest:
    return ApiRequest("GET", DEAD_EVENTS.format(slug=slug))


def list_shadow_events(slug: str) -> ApiRequest:
    return ApiRequest("GET", SHADOW_EVENTS.format(slug=slug))


def get_verdict_summary(slug: str, *, days: int | None = None) -> ApiRequest:
    """Verdict counts and precision over the last ``days`` days, per scope."""
    return ApiRequest("GET", VERDICT_SUMMARY.format(slug=slug), params={"days": days})


def list_labelled_signals(
    slug: str,
    *,
    since: str | None = None,
    until: str | None = None,
    verdict: list[str] | None = None,
    scope_type: str | None = None,
    cursor: str | None = None,
    limit: int | None = None,
) -> ApiRequest:
    """One page of labelled signals, oldest bucket first.

    ``since`` / ``until`` go out as the route's ``from`` / ``to`` (both on the
    signal's bucket). ``cursor`` is the previous page's ``next_cursor``.
    """
    return ApiRequest(
        "GET",
        LABELLED_SIGNALS.format(slug=slug),
        params={
            "from": since,
            "to": until,
            "verdict": verdict,
            "scope_type": scope_type,
            "cursor": cursor,
            "limit": limit,
        },
    )
