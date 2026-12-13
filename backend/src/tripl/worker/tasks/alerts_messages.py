"""Message-building helpers for alert deliveries.

Pure rendering/formatting logic extracted from alerts.py so that module stays
under a manageable size.  Nothing here touches Celery or outbound HTTP — all
I/O lives in alerts.py.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta, tzinfo
from html import unescape

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, object_session
from sqlalchemy.sql.elements import ColumnElement

from tripl.alert_templates import (
    ALERT_MESSAGE_FORMAT_PLAIN,
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
    AlertTemplateContext,
    DriftLineFacts,
    SummaryFacts,
    alert_direction_arrow,
    alert_direction_label,
    alert_scope_label,
    build_drift_line,
    escape_alert_value,
    footer_suffix,
    format_alert_bold,
    format_alert_link,
    format_metric_alert_value,
    format_percent_delta,
    get_default_items_template,
    get_default_message_template,
    get_digest_items_template,
    get_digest_message_template,
    has_baseline,
    lifecycle_line,
    normalize_message_template,
    percent_delta_or_none,
    plain_alert_number,
    property_drift_line,
    release_regression_basis,
    render_alert_template,
    render_footer_line,
    scope_has_direction,
    source_freshness_line,
    summary_sentence,
)
from tripl.alert_timeline import (
    BucketClock,
    CatchUp,
    SharedSpike,
    bucket_clock,
    find_catch_ups,
    find_shared_spikes,
    is_recurring,
    item_span,
    recurrence_text,
    reversing_scopes,
    scope_key,
)
from tripl.alerting_matching import (
    SCOPE_LIFECYCLE,
    SCOPE_METRIC,
    SCOPE_PROPERTY_DRIFT,
    SCOPE_RELEASE_REGRESSION,
    SCOPE_SOURCE_FRESHNESS,
    SCOPE_VARIABLE_VALUE_DRIFT,
)
from tripl.anomaly_context import (
    SCOPE_EVENT,
    SCOPE_EVENT_TYPE,
    SCOPE_PROJECT_TOTAL,
    build_alert_item_context,
)
from tripl.core import plan_scope
from tripl.core.alert_schedule import resolve_timezone
from tripl.core.bucketing import to_utc
from tripl.core.dead_events import DEAD_EVENT_DAYS, dead_event_clause
from tripl.core.drift_activity import active_drift_clauses
from tripl.models.alert_delivery import AlertDelivery, AlertDeliveryStatus
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.distribution_drift import DistributionDrift
from tripl.models.domain_enums import DistributionDriftBand, MetricScopeType
from tripl.models.event import Event, EventStatus
from tripl.models.event_type import EventType
from tripl.models.lifecycle_finding import LifecycleFinding, LifecycleFindingKind
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.schema_drift import SchemaDrift
from tripl.models.user import User
from tripl.services import app_settings_service, llm_service
from tripl.services.alert_owner_routing import (
    display_name,
    owned_scope_of,
    resolve_owners_sync,
)
from tripl.services.attribution_text import attribution_line_for_scope
from tripl.services.project_access import project_member_clause
from tripl.services.project_links import project_org_slugs_sync, project_url
from tripl.worker.tasks.alerts_ai_grounding import grounding_lines, history_clause
from tripl.worker.tasks.alerts_health_digest import _health_digest_lines

logger = logging.getLogger(__name__)

DIGEST_WINDOW_DAYS = 7

# How many overdue events the daily sunset alert NAMES. Its "Count:" line is the
# true total either way, resolved by its own COUNT(*) — the same split
# _build_plan_digest_message makes between the counters it reports and the
# ".limit(5)" its "Top anomalies" list is drawn from.
#
# Capped because that message is an outbound payload on a timer: beat's
# "check-deprecated-sunset-events" entry sends it once a day to every enabled
# Slack and email destination, one line per open ``sunset_overdue`` finding.
# Uncapped, the size of that daily payload is bounded by nothing except how many
# deprecated events the project has left running.
#
# 50 and not the digest's 5, because naming the events is the whole reason this
# message exists beside the count. 50 and not more, because ``events.name`` is
# String(500): at 50 lines even all-maximum-width names render under 29k
# characters and stay inside the 40,000 Slack accepts in a "text" field. Past
# that ceiling the POST is REJECTED rather than truncated, and
# check_deprecated_sunset_events turns the raise into a logger.warning and a
# "failed" tally — so the alert would stop arriving and say so nowhere its
# reader looks. The Slack sender escapes ``&``, ``<`` and ``>`` after this
# message is built, which can grow it, so it shortens an escaped message that
# still exceeds the limit (``alerts_channels._fit_slack_text``).
_SUNSET_ALERT_MAX_EVENTS = 50

_AI_EXPLANATION_MAX_ITEMS = 10

# A digest is one delivery covering a whole window, so the immediate path's cap
# would write the note from the first ten of twenty-four items and say nothing
# about the rest — the note would confidently describe less than half the
# morning. Bounded rather than unbounded because the prompt is one LLM
# round-trip inside the send task.
DIGEST_AI_EXPLANATION_MAX_ITEMS = 40
_AI_EXPLANATION_MAX_TOKENS = 250

# How much of what this rule already said about these same scopes goes into the
# prompt. The explanation used to be a pure function of the current bucket, so
# an event drifting for the third day running produced the same paragraph three
# times and the reader learned nothing from the repeat.
_AI_HISTORY_MAX_DELIVERIES = 3
_AI_HISTORY_WINDOW = timedelta(days=7)
# Prior explanations are 2-4 sentences; keep a readable head of each so three of
# them cannot crowd out the current items.
_AI_HISTORY_EXPLANATION_CHARS = 320

# Telegram's sendMessage rejects a body over 4096 characters with HTTP 400
# "Bad Request: message is too long".
#
# The ceiling is on rendered LENGTH, not item count. Across the 29 deliveries
# this instance has sent (48 rendered items), a single item runs 97-389
# characters depending on how many of the optional
# drift/details/monitoring/movers/trend lines it carries — a 4x spread, so any
# item count safe for a schema-drift rule overshoots for an event rule carrying
# URLs. At the measured 355-character mean the items alone pass 4096 at 12
# items, and the whole message passes it at 10.
TELEGRAM_MESSAGE_MAX_CHARS = 4096


def telegram_message_length(text: str) -> int:
    """Length of ``text`` the way Telegram counts it.

    The 4096 ceiling is counted in UTF-16 code units — the same units the API
    uses for entity offsets — while ``len`` counts code points. Every character
    outside the BMP (emoji, and the symbols an event name can carry) therefore
    costs two where ``len`` charges one, so a body of 4000 code points can be
    refused at 4400 units. Budgeting in ``len`` is how the previous attempt at
    this ceiling let an oversized message through.
    """
    return len(text.encode("utf-16-le")) // 2


# Markup Telegram parses away before it counts: a tag pair, and the HTML
# entities the escaper produces. Anchored deliberately at a tag-shaped token
# rather than anything greedier, so a literal "<" that survived escaping (it
# cannot, but the length budget must not depend on that) is still counted.
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
# Both slots step over an escaped pair before testing for their terminator,
# because MarkdownV2 escaping puts the terminator itself INSIDE them: a scope
# name holding "]" reaches the label as "\]", and a naive "[^\]]*" cannot cross
# it — the link then matches nothing and stays in the count, URL and all. The
# measurement over-counts and splits a message that would have fitted, silently
# undoing the saving links exist for.
_MARKDOWNV2_LINK_RE = re.compile(
    r"\[((?:\\.|[^\]\\])*)\]\((?:\\.|[^)\\])*\)",
    re.DOTALL,
)
_MARKDOWNV2_ESCAPE_RE = re.compile(r"\\(.)", re.DOTALL)


def telegram_visible_length(text: str, message_format: str) -> int:
    """Length of ``text`` as Telegram counts it AFTER parsing entities.

    The 4096 ceiling applies to what the reader sees, not to the wire bytes: a
    200-character URL hidden behind a 20-character link label costs 20. Counting
    the raw body instead is what made hyperlinks buy nothing — the URL simply
    moved from a visible line into an ``href`` and kept splitting the message.

    Measured on a real 24-item digest: 5,323 raw units against 1,061 visible.
    The difference is the whole feature.
    """
    if message_format == ALERT_MESSAGE_FORMAT_TELEGRAM_HTML:
        # Strip tags FIRST, then unescape: doing it the other way round would
        # turn an escaped "&lt;b&gt;" from a scope name into a tag and delete
        # text the reader can actually see.
        return telegram_message_length(unescape(_HTML_TAG_RE.sub("", text)))
    if message_format == ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2:
        without_links = _MARKDOWNV2_LINK_RE.sub(lambda m: m.group(1), text)
        return telegram_message_length(_MARKDOWNV2_ESCAPE_RE.sub(r"\1", without_links))
    return telegram_message_length(text)


def _resolve_metric_units(
    session: Session | None,
    items: list[AlertDeliveryItem],
    cache: dict[str, str | None] | None,
) -> dict[str, str | None]:
    """Unit per metric-definition id for the delivery's metric-scope items.

    One batched query for all unresolved scope_refs; results land in ``cache``
    (when provided) so a re-render without a session — e.g. the MarkdownV2 →
    plain fallback — reuses them instead of losing the percent formatting.
    """
    units = cache if cache is not None else {}
    if session is None:
        return units
    missing = {
        item.scope_ref
        for item in items
        if item.scope_type == SCOPE_METRIC and item.scope_ref not in units
    }
    if not missing:
        return units
    metric_ids: list[uuid.UUID] = []
    for scope_ref in missing:
        try:
            metric_ids.append(uuid.UUID(scope_ref))
        except ValueError:
            units[scope_ref] = None
    if metric_ids:
        for metric_id, unit in session.execute(
            select(MetricDefinition.id, MetricDefinition.unit).where(
                MetricDefinition.id.in_(metric_ids)
            )
        ).all():
            units[str(metric_id)] = unit
    for scope_ref in missing:
        units.setdefault(scope_ref, None)
    return units


def resolve_bucket_intervals(
    session: Session | None,
    items: list[AlertDeliveryItem],
    scan_interval: str | None,
) -> dict[uuid.UUID, str | None]:
    """The interval each item's bucket was collected at, by item id.

    The delivery's scan interval, except for a catalog metric that collects on
    an interval of its own: a daily ``fact`` metric alerting through an hourly
    scan has a daily bucket, and printing its midnight as a time of day would
    pass the bucket's start off as the moment it fired. One batched query,
    resolved by the caller before the first render so a session-less re-render
    (the MarkdownV2 → plain fallback) writes the same labels.
    """
    metric_ids: set[uuid.UUID] = set()
    for item in items:
        if item.scope_type != SCOPE_METRIC:
            continue
        try:
            metric_ids.add(uuid.UUID(item.scope_ref))
        except ValueError:
            continue
    metric_intervals: dict[str, str | None] = {}
    if session is not None and metric_ids:
        for metric_id, interval in session.execute(
            select(MetricDefinition.id, MetricDefinition.interval).where(
                MetricDefinition.id.in_(metric_ids)
            )
        ).all():
            metric_intervals[str(metric_id)] = interval
    return {
        item.id: (
            metric_intervals.get(item.scope_ref) or scan_interval
            if item.scope_type == SCOPE_METRIC
            else scan_interval
        )
        for item in items
    }


# The parenthetical that rides on ${expected_count} for the one scope whose
# expectation is not a plain baseline. See DEFAULT_ALERT_ITEMS_TEMPLATES.
_ADOPTION_ADJUSTED_LABEL = " (adoption-adjusted)"


def _drift_facts(item: AlertDeliveryItem) -> DriftLineFacts:
    """The delivered item's half of the ``${drift_line}`` contract.

    The wording itself lives in ``alert_templates.build_drift_line``, because
    the rule simulator renders the same firing from a ``SimulatedRuleFiring``
    and the two builders had drifted apart. This adapter and
    its twin in ``services.alerting_rendering`` are the only production
    constructors of the facts, which is what keeps the wording from splitting
    again: a field one side forgets is a field neither side can render.

    Used by both readers of the line — the rendered message and the AI-note
    prompt — so the note cannot quote a different basis from the line it
    annotates.
    """
    return DriftLineFacts(
        scope_type=item.scope_type,
        drift_type=item.drift_type,
        drift_field=item.drift_field,
        sample_value=item.sample_value,
        expected_count=item.expected_count,
        percent_delta=item.percent_delta,
        bucket=item.bucket,
        window_from=item.window_from,
        event_id=item.event_id,
        event_type_id=item.event_type_id,
    )


# Only the volume scopes get a stored attribution (GH #255): the worker computes
# it for project_total / event_type / event anomalies and nothing else.
_ATTRIBUTION_SCOPES = frozenset({SCOPE_PROJECT_TOTAL, SCOPE_EVENT_TYPE, SCOPE_EVENT})


def _unpack_item_context(cached: tuple[str, ...]) -> tuple[str, str, str]:
    """``(sparkline, top_movers, attribution)`` from a cache entry.

    Entries were ``(sparkline, top_movers)`` before the attribution line joined
    them; a two-tuple still unpacks, with no attribution.
    """
    padded = (*cached, "", "", "")
    return padded[0], padded[1], padded[2]


# Where an item's owner names sit in its ``item_context_cache`` entry, after
# (sparkline, top_movers, attribution): resolved once per delivery, so a
# re-render without a session (the MarkdownV2 -> plain fallback) names them too.
_CACHED_OWNERS_AT = 3
# Joins owner names inside a cache entry, which holds strings only.
_OWNER_SEPARATOR = "\x1f"


def _cached_owners(cached: tuple[str, ...]) -> tuple[str, ...]:
    if len(cached) <= _CACHED_OWNERS_AT or not cached[_CACHED_OWNERS_AT]:
        return ()
    return tuple(cached[_CACHED_OWNERS_AT].split(_OWNER_SEPARATOR))


def _resolve_item_owners(
    session: Session | None,
    project_id: uuid.UUID | None,
    items: list[AlertDeliveryItem],
    item_context_cache: dict[uuid.UUID, tuple[str, ...]] | None,
) -> dict[uuid.UUID, tuple[str, ...]]:
    """Owner names per item id for ``${summary_sentence}``, in a few bulk queries.

    The owner set on the event itself (the Owner column of the Events page)
    when it has one; otherwise the owners an owner notification would email
    (``alert_owner_routing``): the event's type's owners, an event type's own,
    a catalog metric's owner. Current project members only. One resolution for
    the whole delivery, never a query per item. Items already in the cache keep
    what it holds. Best-effort like the sparkline: a failed read costs the
    names, not the alert.
    """
    if session is None or project_id is None:
        return {}
    pending = [
        item for item in items if item_context_cache is None or item.id not in item_context_cache
    ]
    if not pending:
        return {}
    try:
        with session.no_autoflush:
            owners = resolve_owners_sync(
                session, project_id, [owned_scope_of(item) for item in pending]
            )
            event_owner = _event_owner_names(session, project_id, pending)
    except Exception:  # noqa: BLE001
        logger.warning("Failed to resolve the alert item owners", exc_info=True)
        return {}
    return {
        item.id: (
            (event_owner[event_id],)
            if (event_id := _item_event_id(item)) in event_owner
            else tuple(contact.name for contact in contacts)
        )
        for item, contacts in zip(pending, owners, strict=True)
    }


def _item_event_id(item: AlertDeliveryItem) -> uuid.UUID | None:
    """The event an item's sentence is about, when it is one event.

    None for a lifecycle item: a silent-successor sentence names the successor,
    not the deprecated event the item hangs on.
    """
    if item.scope_type == MetricScopeType.lifecycle.value:
        return None
    if item.event_id is not None:
        return item.event_id
    if item.scope_type != MetricScopeType.event.value:
        return None
    try:
        return uuid.UUID(str(item.scope_ref))
    except ValueError:
        return None


def _event_owner_names(
    session: Session, project_id: uuid.UUID, items: list[AlertDeliveryItem]
) -> dict[uuid.UUID, str]:
    """The owner set on each event, by event id, in one query; members only."""
    event_ids = {event_id for item in items if (event_id := _item_event_id(item)) is not None}
    if not event_ids:
        return {}
    rows = session.execute(
        select(Event.id, User.name, User.email)
        .join(User, User.id == Event.owner_id)
        .where(
            Event.project_id == project_id,
            Event.id.in_(event_ids),
            project_member_clause(User.id, project_id),
        )
    ).all()
    return {event_id: display_name(name, email or "") for event_id, name, email in rows}


def _load_item_attribution(
    session: Session,
    scan_config_id: uuid.UUID,
    item: AlertDeliveryItem,
) -> str:
    """The stored attribution one-liner for a volume item, or ``""``.

    Read from ``metric_anomaly_attributions`` — the row the metrics worker wrote
    at detection time — so the alert quotes the same numbers as the Why panel.
    Best-effort like the sparkline: a failed read costs the line, not the alert.
    """
    if item.scope_type not in _ATTRIBUTION_SCOPES:
        return ""
    try:
        with session.no_autoflush:
            return attribution_line_for_scope(
                session,
                scan_config_id=scan_config_id,
                scope_type=item.scope_type,
                scope_ref=item.scope_ref,
                bucket=item.bucket,
                direction=item.direction,
            )
    except Exception:  # noqa: BLE001
        logger.warning("Failed to load the alert item attribution", exc_info=True)
        return ""


def _build_item_template_context(
    item: AlertDeliveryItem,
    *,
    message_format: str,
    session: Session | None = None,
    scan_config_id: uuid.UUID | None = None,
    item_context_cache: dict[uuid.UUID, tuple[str, ...]] | None = None,
    metric_unit: str | None = None,
    clock: BucketClock | None = None,
    scope_timeline: str = "",
    bucket_interval: str | None = None,
    owners: tuple[str, ...] = (),
) -> AlertTemplateContext:
    """The per-item variables.

    ``bucket_interval`` lets ``${summary_sentence}`` say "between 14:00 and
    15:00" rather than "at 14:00"; ``owners`` are the names it ends on (see
    :func:`_resolve_item_owners`), read from the cache when the item is in it.

    ``clock`` writes ``${bucket_label}``; None writes it in UTC. ``scope_timeline``
    is already-escaped markup (see :func:`_scope_timeline`), empty outside a
    digest.
    """
    scope_label = alert_scope_label(item.scope_type)
    item_clock = clock or bucket_clock([item], None)
    bucket_label = item_clock.item_label(item)
    # A digest line covers a run of buckets, not one: its numbers and
    # ``bucket_label`` are the PEAK bucket's, the span is the latest run's and
    # the episode count says the scope fired in separate runs inside the window
    # (``alert_flush._rehydrate``). All three collapse to ``bucket_label`` and
    # two empty strings for a single-bucket line, so a one-hour incident reads
    # exactly as it did before spans existed.
    span_label = item_clock.run_label(item, bucket_interval)
    peak_label = item_clock.peak_label(item)
    episodes = getattr(item, "episodes", None) or 1
    episodes_label = f" · {episodes} episodes" if episodes > 1 else ""
    recurrence = recurrence_text(item, item_clock.zone)
    # An event's catalog entry and its charts are one page: `/events/detail/<id>`
    # redirects to `/monitoring/event/<id>`, and that view carries the field
    # values, meta fields AND the charts. So for event-scoped rows both builders
    # produce the same URL, and printing it twice under two labels made every
    # item look like it offered a choice it did not. The two still differ for
    # event-type and project-total scopes — monitoring points at the scope's own
    # page, details at the underlying event — so the lines collapse only when
    # they genuinely coincide. Both template variables stay populated either way,
    # so custom templates referencing ${monitoring_url} are unaffected.
    details_line = f"\n  details: {item.details_path}" if item.details_path else ""
    monitoring_line = (
        f"\n  monitoring: {item.monitoring_path}"
        if item.monitoring_path and item.monitoring_path != item.details_path
        else ""
    )
    # Release regressions and value drifts reuse the same three drift columns to
    # say different things (version/kind/previous release, variable/observed
    # values), so the per-scope wording lives in one shared builder that the
    # rule simulator's preview calls too.
    drift_line = build_drift_line(_drift_facts(item))

    # Explainability context — sparkline + top movers. The (sparkline,
    # top_movers) pair is format-independent and the only DB-touching part of
    # the render, so we cache it per item: a re-render in a different format
    # (e.g. the MarkdownV2→plain fallback) reuses it instead of re-querying.
    sparkline = ""
    top_movers = ""
    attribution = ""
    cached = item_context_cache.get(item.id) if item_context_cache is not None else None
    if cached is not None:
        sparkline, top_movers, attribution = _unpack_item_context(cached)
        owners = _cached_owners(cached)
    elif session is not None and scan_config_id is not None:
        try:
            sparkline, top_movers = build_alert_item_context(
                session,
                scan_config_id=scan_config_id,
                scope_type=item.scope_type,
                scope_ref=item.scope_ref,
                bucket=item.bucket,
            )
        except Exception:  # noqa: BLE001
            logger.warning("Failed to build alert item context", exc_info=True)
        attribution = _load_item_attribution(session, scan_config_id, item)
        if item_context_cache is not None:
            item_context_cache[item.id] = (
                sparkline,
                top_movers,
                attribution,
                _OWNER_SEPARATOR.join(owners),
            )
    sparkline_line = f"\n  trend: {sparkline}" if sparkline else ""
    top_movers_line = f"\n  movers: {top_movers}" if top_movers else ""
    attribution_line = f"\n  why: {attribution}" if attribution else ""

    sentence = summary_sentence(
        SummaryFacts(
            drift=_drift_facts(item),
            scope_name=item.scope_name,
            direction=item.direction,
            actual_count=item.actual_count,
            metric_unit=metric_unit,
            when=item_clock.span_label(item.bucket, bucket_interval),
            owners=owners,
        )
    )

    variables = {
        "scope_name": escape_alert_value(item.scope_name, message_format),
        "scope_type": escape_alert_value(item.scope_type, message_format),
        "summary_sentence": escape_alert_value(sentence, message_format),
        "scope_label": escape_alert_value(scope_label, message_format),
        "direction": escape_alert_value(item.direction, message_format),
        "direction_label": escape_alert_value(
            alert_direction_label(item.scope_type, item.direction), message_format
        ),
        # Percent-unit catalog metrics render stored fractions ×100 with a "%"
        # suffix; every other unit/scope passes the raw float through to the
        # shared stringifier unchanged. percent_delta stays a relative change.
        "actual_count": escape_alert_value(
            format_metric_alert_value(item.actual_count, metric_unit), message_format
        ),
        "expected_count": escape_alert_value(
            format_metric_alert_value(item.expected_count, metric_unit), message_format
        ),
        # Sits ON the number a reader would otherwise take for a raw count, so
        # the qualification arrives before the misreading rather than a line
        # after it. Empty for every scope whose expectation IS a baseline.
        "expected_basis": escape_alert_value(
            _ADOPTION_ADJUSTED_LABEL
            if item.scope_type == SCOPE_RELEASE_REGRESSION and has_baseline(item.expected_count)
            else "",
            message_format,
        ),
        "absolute_delta": escape_alert_value(
            format_metric_alert_value(item.absolute_delta, metric_unit), message_format
        ),
        # ${percent_delta} stays a BARE NUMBER on purpose, including the "0.0"
        # placeholder at a zero baseline. Its documented contract is a number the
        # operator composes with their own units and separators, so emitting
        # prose here would break arithmetic-shaped custom templates mid-string.
        # The default templates therefore use ${percent_delta_label} instead,
        # which is the variable that names the undefined ratio. A rule whose
        # operator SAVED a custom items_template before that switch still prints
        # "0.0%" and no code may rewrite their string — that is documented for
        # operators in website/docs/use/alerting.md ("Message templates").
        "percent_delta": escape_alert_value(f"{item.percent_delta:.1f}", message_format),
        "percent_delta_label": escape_alert_value(
            format_percent_delta(item.percent_delta, item.expected_count), message_format
        ),
        "bucket": escape_alert_value(item.bucket, message_format),
        "bucket_label": escape_alert_value(bucket_label, message_format),
        "span_label": escape_alert_value(span_label, message_format),
        "peak_label": escape_alert_value(peak_label, message_format),
        "episodes_label": escape_alert_value(episodes_label, message_format),
        # Already-escaped markup carrying its own links, like ``scope_link``.
        "scope_timeline": scope_timeline,
        # The separator rides inside the variable, so a first delivery leaves
        # no dangling " · " at the end of the line.
        "recurrence": escape_alert_value(f" · {recurrence}" if recurrence else "", message_format),
        "details_url": escape_alert_value(item.details_path or "", message_format),
        "monitoring_url": escape_alert_value(item.monitoring_path or "", message_format),
        "details_line": escape_alert_value(details_line, message_format),
        "monitoring_line": escape_alert_value(monitoring_line, message_format),
        "drift_field": escape_alert_value(item.drift_field or "", message_format),
        "drift_type": escape_alert_value(item.drift_type or "", message_format),
        "sample_value": escape_alert_value(item.sample_value or "", message_format),
        "drift_line": escape_alert_value(drift_line, message_format),
        "sparkline": escape_alert_value(sparkline, message_format),
        "top_movers": escape_alert_value(top_movers, message_format),
        "sparkline_line": escape_alert_value(sparkline_line, message_format),
        "top_movers_line": escape_alert_value(top_movers_line, message_format),
        "attribution": escape_alert_value(attribution, message_format),
        "attribution_line": escape_alert_value(attribution_line, message_format),
        # A digest groups by direction, so a reader who has scrolled past the
        # heading has nothing else telling them which way the number moved —
        # the sign alone does not, because format_percent_delta prints an
        # unsigned magnitude for a spike. A drift gets a diamond: it went
        # neither way.
        "direction_arrow": alert_direction_arrow(item.scope_type, item.direction),
        # Already-escaped markup: NOT passed through escape_alert_value, which
        # would turn the tags into literal text. format_alert_link escapes the
        # label and the URL separately, because the two slots have different
        # rules — a backslash-escaped URL inside MarkdownV2 parentheses 404s.
        "scope_link": format_alert_link(item.scope_name, item.details_path or "", message_format),
    }
    return AlertTemplateContext(variables=variables, message_format=message_format)


def _digest_split(
    items: list[AlertDeliveryItem],
) -> tuple[
    list[AlertDeliveryItem],
    list[AlertDeliveryItem],
    list[AlertDeliveryItem],
    list[AlertDeliveryItem],
]:
    """``(drops, spikes, drifts, unbaselined)``: one split for the headline and the groups.

    The headline says "3 new" and ``_digest_groups`` builds the group under it,
    so the two cannot be allowed to bucket one item differently. A drift is
    asked first: it went neither up nor down (``scope_has_direction``), and a
    schema drift's expected count of 0 would otherwise file it as new.
    ``has_baseline`` decides "new", never a sign test: a signed catalog metric
    at a baseline of -100 is an ordinary drop or spike with a real percent, and
    filing it under "new" both miscounted the headline and made it ineligible
    to be named the worst mover.
    """
    drops: list[AlertDeliveryItem] = []
    spikes: list[AlertDeliveryItem] = []
    drifts: list[AlertDeliveryItem] = []
    unbaselined: list[AlertDeliveryItem] = []
    for item in items:
        if not scope_has_direction(item.scope_type):
            drifts.append(item)
        elif not has_baseline(item.expected_count):
            unbaselined.append(item)
        elif item.direction == "spike":
            spikes.append(item)
        else:
            drops.append(item)
    return drops, spikes, drifts, unbaselined


def _drift_count(count: int) -> str:
    return f"{count} drift" if count == 1 else f"{count} drifts"


def _digest_headline(items: list[AlertDeliveryItem], total: int) -> str:
    """ "24 alerts · 7 down, 17 up · worst checkout:complete:annual -86%".

    Deterministic on purpose. This is the line that lands in a phone's
    notification preview, so it must be true on the delivery where the LLM is
    off, times out, or spends its first 230 characters clearing its throat —
    and it must name the worst DROP, because that is what a reader triaging a
    morning digest is looking for.
    """
    if not items:
        return f"{total} alerts"
    downs, ups, drifts, new = _digest_split(items)
    parts = [f"{total} alerts"]
    counts = [
        f"{len(downs)} down" if downs else "",
        f"{len(ups)} up" if ups else "",
        _drift_count(len(drifts)) if drifts else "",
        f"{len(new)} new" if new else "",
    ]
    counted = ", ".join(part for part in counts if part)
    if counted:
        parts.append(counted)
    # A drop before a spike, and a first-time incident before a recurring one:
    # a scope that has fired every day for months is the least likely line to
    # be the news, and naming it here made a routine morning read like an
    # outage. A recurring item is still named when nothing else moved.
    fresh_downs = [item for item in downs if not is_recurring(item)]
    fresh_ups = [item for item in ups if not is_recurring(item)]
    worst = next(
        (
            max(group, key=lambda i: abs(i.percent_delta))
            for group in (fresh_downs, fresh_ups, downs, ups)
            if group
        ),
        None,
    )
    if worst is not None:
        arrow = "down" if worst.direction != "spike" else "up"
        parts.append(f"worst {worst.scope_name} {arrow} {abs(worst.percent_delta):.0f}%")
    return " · ".join(parts)


def _digest_window_label(
    items: list[AlertDeliveryItem],
    timezone_name: str | None,
    bucket_intervals: Mapping[uuid.UUID, str | None] | None = None,
) -> str:
    """The period the digest covers, in the PROJECT's clock.

    The reader set "daily at 10:00" as a wall-clock time in their own zone;
    telling them the window in UTC would make them do the arithmetic the
    schedule already did for them. Written by the same clock as each line's
    ``${bucket_label}`` (see :meth:`BucketClock.window_label`), so the lines
    never disagree with the window above them.
    """
    return bucket_clock(items, timezone_name, bucket_intervals).window_label(items)


_WINDOW_LABEL_SEPARATOR = " · "


def _join_window_label(window_label: str, part_label: str) -> str:
    """The window line, carrying the part marker when the digest needs one.

    Either half may be empty — a digest whose items all lost their bucket has no
    window, and the overwhelming majority of digests are one message and have no
    part — so this never leaves a dangling separator for the reader to wonder at.
    """
    return _WINDOW_LABEL_SEPARATOR.join(part for part in (window_label, part_label) if part)


def _digest_groups(
    items: list[AlertDeliveryItem],
) -> list[tuple[str, list[AlertDeliveryItem]]]:
    """Order a digest's items the way a person triages one.

    DROPS FIRST, and that ordering is the whole point. A drop needs an existing
    baseline to be a drop at all, so it is structurally the smaller class — and
    a fall in a checkout, login or payment event is close to always the thing
    worth acting on before a rise in an impression counter. Ordered the other
    way round, on a real 24-item morning the two revenue-shaped drops sat about
    thirty phone-lines below the fold.

    NO-BASELINE ITEMS GET THEIR OWN TRAILING GROUP rather than the top of the
    spikes. Sorting by percent puts them first by construction (an undefined
    ratio has no magnitude to rank), which is exactly backwards: a counter that
    went from nothing to something is usually a new event shipping, not an
    incident, and it was crowding out the items that were.

    DRIFTS GET A GROUP OF THEIR OWN, ahead of the new ones. A schema,
    distribution, value or property drift went neither up nor down, and its
    counts are rows of the windows compared, so under "up" it was a false
    spike, and under "new" it was a false first sighting. Nothing ranks a drift,
    so the group keeps the delivery's order.

    ONE SCOPE'S LINES STAY TOGETHER, oldest first. A scope that fired twice in
    one direction is ranked by its bigger move and its two lines follow each
    other, each with its own time, rather than being split by whatever ranked
    between them. A scope that dropped AND spiked keeps one line under each
    heading — the headline counts incidents per direction and the groups must
    count the same — and the two lines name each other through
    ``${scope_timeline}``.

    RECURRING SCOPES GO LAST INSIDE EACH GROUP. A scope whose incident was
    delivered before (``alert_timeline.is_recurring``) is listed after every
    first-time one, so what is new this morning is read first. It stays under
    its direction's heading, so the counts do not move, and its line carries
    ``${recurrence}`` to say why it sits low.
    """
    drops, spikes, drifts, unbaselined = _digest_split(items)

    by_percent = lambda item: -abs(item.percent_delta)  # noqa: E731
    by_absolute = lambda item: -abs(item.actual_count - item.expected_count)  # noqa: E731
    in_order = lambda _item: 0.0  # noqa: E731
    groups: list[tuple[str, list[AlertDeliveryItem]]] = []
    if drops:
        groups.append((f"{len(drops)} down", _by_scope_then_time(drops, by_percent)))
    if spikes:
        groups.append((f"{len(spikes)} up", _by_scope_then_time(spikes, by_percent)))
    if drifts:
        groups.append((_drift_count(len(drifts)), _by_scope_then_time(drifts, in_order)))
    if unbaselined:
        groups.append((f"{len(unbaselined)} new", _by_scope_then_time(unbaselined, by_absolute)))
    return groups


def _by_scope_then_time(
    group: list[AlertDeliveryItem],
    rank: Callable[[AlertDeliveryItem], float],
) -> list[AlertDeliveryItem]:
    """``group`` ordered by each scope's best ``rank``, then each scope's lines by time.

    First-time scopes come before recurring ones; a scope counts as recurring
    only when every line of it in ``group`` is. Ties between scopes keep the
    delivery's order, which is what the drift group, ranked by nothing,
    relies on.
    """
    best: dict[tuple[str, str], float] = {}
    first_seen: dict[tuple[str, str], int] = {}
    fresh: set[tuple[str, str]] = set()
    for index, item in enumerate(group):
        key = scope_key(item)
        best[key] = min(best.get(key, rank(item)), rank(item))
        first_seen.setdefault(key, index)
        if not is_recurring(item):
            fresh.add(key)
    return sorted(
        group,
        key=lambda item: (
            scope_key(item) not in fresh,
            best[scope_key(item)],
            first_seen[scope_key(item)],
            to_utc(item.bucket),
        ),
    )


# A scope rarely has more than two incidents in one digest (the collection keeps
# one line per scope and direction), but a drained backlog can carry more, and
# the timeline must stay one short line.
_SCOPE_TIMELINE_MAX_INCIDENTS = 4
_SCOPE_TIMELINE_VERBS = {"drop": "dropped", "spike": "spiked"}


def _scope_timeline(
    item: AlertDeliveryItem,
    timelines: Mapping[tuple[str, str], list[AlertDeliveryItem]],
    clock: BucketClock,
    message_format: str,
) -> str:
    """ " ↕ dropped at 03:00, spiked at 14:00", each part linked to its incident.

    The same text on every line of the scope, in time order, so whichever of
    the two lines a reader meets first tells them the order and offers the
    other. Each part is escaped as a link label by ``format_alert_link``, and
    the separators go through the escaper too, so nothing reaches a MarkdownV2
    body unescaped. Empty for a scope that moved one way only.
    """
    incidents = timelines.get(scope_key(item))
    if not incidents:
        return ""
    # A scope with more incidents than fit shows the run that holds this
    # line's own incident, so no line points only at the others.
    own = next((index for index, other in enumerate(incidents) if other.id == item.id), 0)
    start = min(
        max(own - _SCOPE_TIMELINE_MAX_INCIDENTS + 1, 0),
        max(len(incidents) - _SCOPE_TIMELINE_MAX_INCIDENTS, 0),
    )
    shown = incidents[start : start + _SCOPE_TIMELINE_MAX_INCIDENTS]
    parts = [
        format_alert_link(
            f"{_SCOPE_TIMELINE_VERBS.get(incident.direction, incident.direction)} "
            f"at {clock.item_label(incident, after=shown[index - 1] if index else None)}",
            incident.details_path or "",
            message_format,
        )
        for index, incident in enumerate(shown)
    ]
    if start:
        parts.insert(0, escape_alert_value(f"+{start} earlier", message_format))
    later = len(incidents) - start - len(shown)
    if later:
        parts.append(escape_alert_value(f"+{later} more", message_format))
    separator = escape_alert_value(", ", message_format)
    return f" {escape_alert_value('↕', message_format)} {separator.join(parts)}"


def _build_items_text(
    items: list[AlertDeliveryItem],
    *,
    message_format: str,
    items_template: str | None,
    session: Session | None = None,
    scan_config_id: uuid.UUID | None = None,
    item_context_cache: dict[uuid.UUID, tuple[str, ...]] | None = None,
    metric_units_cache: dict[str, str | None] | None = None,
    digest: bool = False,
    clock: BucketClock | None = None,
    timeline_items: list[AlertDeliveryItem] | None = None,
    group_notes: bool = False,
    project_id: uuid.UUID | None = None,
    bucket_intervals: Mapping[uuid.UUID, str | None] | None = None,
) -> str:
    """Render every item it is given, whole.

    Deliberately has no length budget of its own. It used to stop at the first
    item that would not fit and append a "+N more of 14 not shown" tail, which
    dropped matched scopes that the success path then stamped as notified. What
    a channel with a per-message ceiling does instead is carry fewer items per
    message and send more messages — see :func:`split_telegram_messages`, which
    chooses the subsets and hands them here one group at a time.

    ``items_template`` None renders each item through the format's default, a
    drift through the drift default, which drops the direction and counts.

    ``clock`` writes each item's ``${bucket_label}``; None writes them in UTC.
    ``timeline_items`` is the whole digest when ``items`` is one message's
    share of it, so a drop in this message still names the spike in the next.

    ``group_notes`` adds ``_digest_group_note`` beside a digest's headings. Only
    the default templates ask for it: a template the user saved renders exactly
    as it did before the notes existed.

    ``project_id`` lets ``${summary_sentence}`` name owners. They are looked
    up only when the template in use asks for the sentence: the immediate
    defaults do, the digest's do not, and a saved template only if it says so.
    """
    metric_units = _resolve_metric_units(session, items, metric_units_cache)
    wants_sentence = (
        "summary_sentence" in items_template if items_template is not None else not digest
    )
    owners_by_item = (
        _resolve_item_owners(session, project_id, items, item_context_cache)
        if wants_sentence
        else {}
    )
    intervals = bucket_intervals or {}
    item_clock = clock or bucket_clock(items, None)
    timelines = (
        reversing_scopes(items if timeline_items is None else timeline_items) if digest else {}
    )

    def render_one(item: AlertDeliveryItem) -> str:
        template = items_template
        if template is None:
            template = (
                get_digest_items_template(message_format, item.scope_type)
                if digest
                else get_default_items_template(message_format, item.scope_type)
            )
        return render_alert_template(
            template,
            _build_item_template_context(
                item,
                message_format=message_format,
                session=session,
                scan_config_id=scan_config_id,
                item_context_cache=item_context_cache,
                metric_unit=(
                    metric_units.get(item.scope_ref) if item.scope_type == SCOPE_METRIC else None
                ),
                clock=item_clock,
                scope_timeline=_scope_timeline(item, timelines, item_clock, message_format),
                bucket_interval=intervals.get(item.id),
                owners=owners_by_item.get(item.id, ()),
            ),
        ).rstrip()

    if not digest:
        return "\n".join(line for line in (render_one(item) for item in items) if line)

    # Headings are ESCAPED FIRST and bolded second. Wrapping first and escaping
    # the result turns the markup into literal text; and a heading is the one
    # string in the body built at runtime rather than read off an item, which
    # is where that has been got wrong before.
    blocks: list[str] = []
    for heading, group in _digest_groups(items):
        rendered = [line for line in (render_one(item) for item in group) if line]
        if not rendered:
            continue
        label = format_alert_bold(escape_alert_value(heading, message_format), message_format)
        note = (
            escape_alert_value(_digest_group_note(group[0]), message_format) if group_notes else ""
        )
        blocks.append("\n".join([label + note, *rendered]))
    return "\n\n".join(blocks)


def _digest_group_note(item: AlertDeliveryItem) -> str:
    """What a drift or "new" group means, said beside its heading; "" for up and down.

    For the reader who did not set the rule up: "3 new" alone reads as three
    breakages, when a scope with no earlier volume is usually something that
    just shipped, and "2 drifts" says nothing about what moved. "down" and "up"
    need no note. Bucketed exactly as ``_digest_split``.
    """
    if not scope_has_direction(item.scope_type):
        return " (the data changed shape, not volume)"
    if not has_baseline(item.expected_count):
        return " (usually a launch, not a breakage)"
    return ""


def _org_slug_of(project: Project | None, session: Session | None = None) -> str:
    """The ``${org_slug}`` of ``project`` (F20 PR8); empty without a project.

    Read on the session the project was loaded on when the caller has none to
    hand (the subject builder): every caller here is a sync worker path.
    """
    if project is None:
        return ""
    bound = session if session is not None else object_session(project)
    if bound is None:
        return ""
    return project_org_slugs_sync(bound, [project.id]).get(project.id, "")


def _build_template_context(
    delivery: AlertDelivery,
    *,
    destination: AlertDestination,
    rule: AlertRule,
    scan_name: str,
    project: Project | None,
    message_format_override: str | None = None,
    session: Session | None = None,
    item_context_cache: dict[uuid.UUID, tuple[str, ...]] | None = None,
    metric_units_cache: dict[str, str | None] | None = None,
    items: list[AlertDeliveryItem] | None = None,
    summary_items: list[AlertDeliveryItem] | None = None,
    part_label: str = "",
    digest: bool = False,
    ai_explanation: str | None = None,
    project_timezone: str | None = None,
    bucket_intervals: Mapping[uuid.UUID, str | None] | None = None,
) -> AlertTemplateContext:
    message_format = message_format_override or rule.message_format or ALERT_MESSAGE_FORMAT_PLAIN
    # The two templates are INDEPENDENT operator signals and are gated
    # separately. A rule that saved a custom message_template and left the item
    # template alone must still get the compact digest items — reading one
    # column to decide both would hand it the verbose ones. None: the defaults,
    # which ``_build_items_text`` picks per item, since a drift has its own.
    items_template = normalize_message_template(rule.items_template)
    # ``items`` is one message's share of a delivery split across several (see
    # split_telegram_messages). Its count, not the delivery's, is what the
    # header may claim: a reader looking at message 2 of 2 counts what is in
    # front of them, and the dispatch-side chunking already gives each of its
    # chunks its own matched_count for the same reason.
    rendered_items = delivery.items if items is None else items
    rendered_count = delivery.matched_count if items is None else len(items)
    # ...but the SUMMARY is the other half of that split, and it does not follow
    # the same rule. ``${matched_count}`` counts what is in front of the reader;
    # ``${headline}`` and ``${window_label}`` describe the digest, which is one
    # thing however many messages carry it. Computing them per part would have
    # message 2 of 3 announce "9 alerts" over its own share and name a window
    # that closes hours before the digest's does — three disagreeing summaries
    # of one morning, which is exactly the reading a digest exists to prevent.
    summarised_items = rendered_items if summary_items is None else summary_items
    summarised_count = rendered_count if summary_items is None else len(summary_items)
    # Built from the WHOLE digest for the same reason: whether a line's time
    # carries a date follows the window line, and every part shows that one.
    clock = bucket_clock(summarised_items, project_timezone, bucket_intervals)

    variables = {
        "project_name": escape_alert_value(project.name if project else "", message_format),
        "project_slug": escape_alert_value(project.slug if project else "", message_format),
        "org_slug": escape_alert_value(_org_slug_of(project, session), message_format),
        "channel": escape_alert_value(destination.type, message_format),
        "destination_name": escape_alert_value(destination.name, message_format),
        "rule_name": escape_alert_value(rule.name, message_format),
        "scan_name": escape_alert_value(scan_name, message_format),
        "matched_count": escape_alert_value(rendered_count, message_format),
        "items_count": escape_alert_value(rendered_count, message_format),
        "items_text": _build_items_text(
            rendered_items,
            message_format=message_format,
            items_template=items_template,
            session=session,
            scan_config_id=delivery.scan_config_id,
            item_context_cache=item_context_cache,
            metric_units_cache=metric_units_cache,
            digest=digest,
            clock=clock,
            timeline_items=summarised_items,
            group_notes=(
                items_template is None and normalize_message_template(rule.message_template) is None
            ),
            project_id=delivery.project_id,
            bucket_intervals=bucket_intervals,
        ),
        # A deterministic summary line, computed here and never by the model.
        # It is what lands in the phone's notification preview, so it has to be
        # true on every delivery including the one where the LLM is off, times
        # out, or writes 230 characters of preamble before saying anything.
        "headline": escape_alert_value(
            _digest_headline(summarised_items, summarised_count), message_format
        ),
        # An immediate alert arrives AT the anomaly, so "when" is implicit. A
        # digest is decoupled from its data by up to a whole day, and nothing
        # else in the compact line carries a timestamp.
        #
        # The part marker rides here rather than on the headline because the
        # headline is what a phone shows in its notification preview, where
        # "24 alerts, 7 down" is the useful sentence and "(2/3)" is noise. On
        # the line below it, it is the answer to the question a whole-digest
        # headline provokes: the reader counts nine items under "24 alerts" and
        # needs to be told the other fifteen are in the neighbouring messages.
        "window_label": escape_alert_value(
            _join_window_label(
                clock.window_label(summarised_items) if digest else "",
                part_label,
            ),
            message_format,
        ),
        # Pre-escaped and pre-wrapped: it carries its own trailing blank line so
        # the template needs no conditional, and it is empty when there is no
        # note rather than leaving a hole.
        "ai_explanation_block": (
            f"{format_alert_bold('AI', message_format)} "
            f"{escape_alert_value(ai_explanation, message_format)}\n\n"
            if ai_explanation
            else ""
        ),
        "footer_line": render_footer_line(destination.type, message_format),
    }
    return AlertTemplateContext(variables=variables, message_format=message_format)


def _render_delivery_message(
    delivery: AlertDelivery,
    *,
    destination: AlertDestination,
    rule: AlertRule,
    scan_name: str,
    project: Project | None,
    message_format_override: str | None = None,
    session: Session | None = None,
    item_context_cache: dict[uuid.UUID, tuple[str, ...]] | None = None,
    metric_units_cache: dict[str, str | None] | None = None,
    items: list[AlertDeliveryItem] | None = None,
    summary_items: list[AlertDeliveryItem] | None = None,
    part_label: str = "",
    digest: bool = False,
    ai_explanation: str | None = None,
    project_timezone: str | None = None,
    bucket_intervals: Mapping[uuid.UUID, str | None] | None = None,
) -> tuple[str, str]:
    """Render (message, message_format) for a delivery.

    ``items`` renders a subset — one message's share of a delivery split across
    several. None means the whole delivery, which is what every channel without
    a per-message ceiling gets.

    ``summary_items`` is what the digest header DESCRIBES, which on a split is
    not what the body lists: every part summarises the whole digest and carries
    ``part_label`` to say which slice of it the reader is holding.

    ``digest`` selects the compact grouped layout. It is a parameter rather
    than something read off the destination, because the caller is the only
    thing that knows: the drain arm ships a genuine digest from a destination
    whose cadence has already been cleared.

    ``bucket_intervals`` (see :func:`resolve_bucket_intervals`) tells a daily
    bucket's line to show its date alone.
    """
    template = normalize_message_template(rule.message_template)
    context = _build_template_context(
        delivery,
        destination=destination,
        rule=rule,
        scan_name=scan_name,
        project=project,
        message_format_override=message_format_override,
        session=session,
        item_context_cache=item_context_cache,
        metric_units_cache=metric_units_cache,
        items=items,
        summary_items=summary_items,
        part_label=part_label,
        digest=digest,
        ai_explanation=ai_explanation,
        project_timezone=project_timezone,
        bucket_intervals=bucket_intervals,
    )
    if template is None:
        template = (
            get_digest_message_template(context.message_format)
            if digest
            else get_default_message_template(context.message_format)
        )
    return render_alert_template(template, context).rstrip(), context.message_format


def split_telegram_messages(
    delivery: AlertDelivery,
    *,
    destination: AlertDestination,
    rule: AlertRule,
    scan_name: str,
    project: Project | None,
    message: str,
    message_format: str,
    items: list[AlertDeliveryItem] | None = None,
    summary_items: list[AlertDeliveryItem] | None = None,
    session: Session | None = None,
    item_context_cache: dict[uuid.UUID, tuple[str, ...]] | None = None,
    metric_units_cache: dict[str, str | None] | None = None,
    ai_explanation: str | None = None,
    max_chars: int = TELEGRAM_MESSAGE_MAX_CHARS,
    digest: bool = False,
    part_offset: int = 0,
    project_timezone: str | None = None,
    bucket_intervals: Mapping[uuid.UUID, str | None] | None = None,
) -> list[tuple[str, list[AlertDeliveryItem]]]:
    """``message`` as one or more messages that each clear Telegram's ceiling.

    Returns (text, the items that text carries) in send order, so the caller
    knows exactly what has gone out if a later message fails.

    ``message`` is the already-rendered whole — the caller needs it anyway for
    the payload snapshot — so the common case, which is every first attempt,
    costs one length check and no re-render at all. Only when it does not fit
    are the items packed greedily into messages, each one measured as the reader
    will receive it: header, items and AI note assembled and counted in
    Telegram's UTF-16 units. That is what the reserve-based budget it replaces
    could only estimate — the header comes from a user-editable template and the
    AI note from a language model, so both could exceed their reserve and no
    items budget could see it.

    The AI note rides on the first message only. It summarises the whole
    delivery, and repeating it under every part would cost the reader nothing
    but length.

    A digest's HEADER, by contrast, is repeated on every part and describes the
    whole digest on each — the reader is holding one digest, not three — with a
    "2/3" marker on the window line saying which slice the body under it is.
    ``items`` and ``summary_items`` are how those two halves differ: ``items``
    is the set to PACK, ``summary_items`` the whole the header DESCRIBES. They
    are the same set on a first attempt, so ``summary_items`` may be left None;
    a Telegram RESUME packs only the undelivered remainder and has to hand in
    the whole delivery, or every part of the retry summarises the remainder and
    the reader gets "9 alerts" under two earlier messages that said 24.
    Deriving it from ``items`` here, as this did, silently
    undid the answer the caller had already worked out for the unsplit render.

    ``part_offset`` is how many messages of this delivery the reader ALREADY
    has from earlier attempts, and it continues the marker across them. Without
    it a resumed 24-item digest numbers its remainder "1/2", "2/2" under a "1/3"
    and "2/3" still on the reader's screen, which reads as a second digest
    rather than the rest of one. The denominator is a running total and may
    exceed what an earlier message named: "3/4" after "1/3" says the digest took
    one message more than first planned, which is true, and is the honest
    version of a count that restarts. It also means a resumed digest cannot take
    the no-re-render shortcut above — ``message`` arrived without a marker.

    Nothing is ever dropped: an item too long to share a message gets one of its
    own. A SINGLE item that alone exceeds the ceiling is the one thing this
    cannot fix — it is returned as its own message and Telegram refuses it, so
    the delivery fails visibly instead of quietly losing the item.
    """
    delivery_items = delivery.items if items is None else items
    # What every part's HEADER describes, which on a resume is not what it
    # lists. None means the two are the same set, which is every first attempt.
    summarised_items = delivery_items if summary_items is None else summary_items

    def render_part(
        part: list[AlertDeliveryItem], *, with_ai_note: bool, part_label: str = ""
    ) -> str:
        text, part_format = _render_delivery_message(
            delivery,
            destination=destination,
            rule=rule,
            scan_name=scan_name,
            project=project,
            message_format_override=message_format,
            session=session,
            item_context_cache=item_context_cache,
            metric_units_cache=metric_units_cache,
            items=part,
            # The header summarises the whole digest on EVERY part — see
            # _build_template_context. Only the digest layout has a header that
            # makes a claim about scope, so nothing else opts in.
            summary_items=summarised_items if digest else None,
            part_label=part_label,
            digest=digest,
            # A digest carries its note INSIDE the layout, above the list, so it
            # is rendered into the part rather than appended after it — and only
            # into the first part, for the same reason the appended one is.
            ai_explanation=ai_explanation if (digest and with_ai_note) else None,
            project_timezone=project_timezone,
            bucket_intervals=bucket_intervals,
        )
        if with_ai_note and ai_explanation and not digest:
            text = _append_ai_explanation(text, ai_explanation, part_format)
        return text

    if len(delivery_items) <= 1 or telegram_visible_length(message, message_format) <= max_chars:
        if not (digest and part_offset):
            return [(message, list(delivery_items))]
        # One message is still SOME message: a resumed digest has to say which,
        # and this one is the last, which is the fact the reader most wants
        # after a failure. ``message`` was rendered without a marker, so it is
        # re-rendered with one and re-MEASURED — stamping it blind is the
        # hazard the packing reserve below exists to prevent, and this path
        # never packed and so has no reserve. If the marker is what pushes it
        # over, fall through and let the packer split it under a budget that
        # does reserve room.
        final_label = f"{part_offset + 1}/{part_offset + 1}"
        only_part = render_part(delivery_items, with_ai_note=True, part_label=final_label)
        if telegram_visible_length(only_part, message_format) <= max_chars:
            return [(only_part, list(delivery_items))]

    # The marker names a total that does not exist until packing has finished,
    # so it cannot be rendered while packing. Instead the packer works to a
    # budget short by the widest marker this delivery could ever carry — it
    # cannot split into more parts than it has items, and ``part_offset`` adds
    # to BOTH sides of the slash — and the finished parts are re-rendered with
    # the real one. Reserving is what stops that second render pushing a part
    # back over the ceiling it was just measured against.
    widest_part = part_offset + len(delivery_items)
    widest_part_label = f"{widest_part}/{widest_part}"
    budget = max_chars - (len(_WINDOW_LABEL_SEPARATOR) + len(widest_part_label) if digest else 0)

    parts: list[tuple[str, list[AlertDeliveryItem]]] = []
    current: list[AlertDeliveryItem] = []
    current_text = ""
    for item in delivery_items:
        candidate = [*current, item]
        candidate_text = render_part(candidate, with_ai_note=not parts)
        # ``current`` being non-empty is what keeps a lone oversized item in:
        # closing an empty message to make room for it would drop it forever.
        if current and telegram_visible_length(candidate_text, message_format) > budget:
            parts.append((current_text, current))
            current = [item]
            current_text = render_part(current, with_ai_note=False)
            continue
        current = candidate
        current_text = candidate_text
    parts.append((current_text, current))
    # A lone part carries no marker — "1/1" is noise on the overwhelming
    # majority of digests — UNLESS the reader already holds earlier ones, where
    # the marker is the only thing telling them this is the last.
    if not digest or (len(parts) == 1 and not part_offset):
        return _footer_on_last_part(parts, message_format)
    relabelled = [
        (
            render_part(
                part_items,
                with_ai_note=index == 0,
                part_label=f"{part_offset + index + 1}/{part_offset + len(parts)}",
            ),
            part_items,
        )
        for index, (_text, part_items) in enumerate(parts)
    ]
    return _footer_on_last_part(relabelled, message_format)


def _prompt_time(bucket: datetime, zone: tzinfo) -> str:
    return f"{to_utc(bucket).astimezone(zone):%Y-%m-%d %H:%M}"


# How many of the scopes that spiked together the prompt names; the count is
# always the full one.
_AI_SHARED_SPIKE_MAX_NAMES = 8

# Said once, under the patterns, and only the sentences that fit what was found.
# A late warehouse load or a backfill produces these shapes, and a note written
# from the numbers alone reached for a release instead — a cause nothing in the
# items showed. But a shared spike alone is also what a campaign or a seasonal
# peak looks like, so only one that follows a drop is offered as late data.
_AI_CATCH_UP_GUIDANCE = (
    "A drop to near zero followed by a spike of about the same size in the same "
    "scope often means the data arrived late (a delivery delay, or a backfill "
    "landing in one bucket) rather than a change in the app."
)
_AI_SHARED_AFTER_GAP_GUIDANCE = (
    "Many scopes spiking in one bucket shortly after others fell to near zero "
    "often means delayed data landing at once."
)
_AI_SHARED_ALONE_GUIDANCE = (
    "Many scopes spiking in one bucket with no drop before it can be late data, "
    "but it is also what a campaign or a seasonal peak looks like; do not call it "
    "late data on this alone."
)
_AI_PATTERN_CAVEAT = (
    "Offer late data as a possibility, not a finding, and prefer anything above "
    "that points elsewhere (an attribution naming a release, a trend). Do not name "
    "a release, platform, time or cause that these lines do not show."
)

_SHARED_SPIKE_KIND_NAMES = {
    "event": "events",
    "event_type": "event types",
    "metric": "metrics",
}


def _catch_up_line(pair: CatchUp, zone: tzinfo) -> str:
    return (
        f"- possible late delivery or backfill: {pair.drop.scope_name} fell to "
        f"{plain_alert_number(pair.drop.actual_count)} against "
        f"{plain_alert_number(pair.drop.expected_count)} expected at "
        f"{_prompt_time(pair.drop.bucket, zone)}, then came in "
        f"{plain_alert_number(pair.excess)} above expected at "
        f"{_prompt_time(pair.spike.bucket, zone)}, close to the "
        f"{plain_alert_number(pair.shortfall)} that went missing"
    )


def _shared_spike_line(spike: SharedSpike, zone: tzinfo) -> str:
    names = [item.scope_name for item in spike.items]
    shown = ", ".join(names[:_AI_SHARED_SPIKE_MAX_NAMES])
    more = len(names) - _AI_SHARED_SPIKE_MAX_NAMES
    kind = _SHARED_SPIKE_KIND_NAMES.get(spike.scope_type, "scopes")
    after = ", shortly after other scopes fell to near zero" if spike.after_gap else ""
    return (
        f"- {len(names)} different {kind} spiked in the same bucket, "
        f"{_prompt_time(spike.bucket, zone)}{after}: {shown}"
        + (f" and {more} more" if more > 0 else "")
    )


def _ai_window_patterns(items: list[AlertDeliveryItem], zone: tzinfo) -> list[str]:
    """The prompt's "patterns" block: two shapes of late data, or nothing.

    Computed here (``alert_timeline``) rather than left to the model to spot,
    because the model reads forty lines of numbers and the times it compares are
    the ones it is worst at; and stated as "possible", because a real outage
    followed by a real surge has the same shape.
    """
    catch_ups = find_catch_ups(items)
    shared_spikes = find_shared_spikes(items)
    if not catch_ups and not shared_spikes:
        return []
    guidance = [
        *([_AI_CATCH_UP_GUIDANCE] if catch_ups else []),
        *([_AI_SHARED_AFTER_GAP_GUIDANCE] if any(s.after_gap for s in shared_spikes) else []),
        *([_AI_SHARED_ALONE_GUIDANCE] if any(not s.after_gap for s in shared_spikes) else []),
        _AI_PATTERN_CAVEAT,
    ]
    return [
        "",
        "Patterns across this window (computed from all the items, not guessed):",
        *(_catch_up_line(pair, zone) for pair in catch_ups),
        *(_shared_spike_line(spike, zone) for spike in shared_spikes),
        " ".join(guidance),
    ]


def _describe_age(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes < 60:
        return f"{max(minutes, 1)}m ago"
    hours = minutes // 60
    if hours < 48:
        return f"{hours}h ago"
    return f"{hours // 24}d ago"


def _recent_alert_history(
    session: Session,
    delivery: AlertDelivery,
    *,
    now: datetime,
) -> list[str]:
    """What this rule already told the reader about these same scopes.

    Matching is by ``scope_ref`` rather than the whole rule: a rule covering a
    hundred events would otherwise drag in unrelated history and the model would
    "recall" something the reader never saw about this event. Only ``sent``
    deliveries count — a failed one was never read, so claiming to have reported
    it would be a lie.

    Returns newest-first prose lines; an empty list simply leaves the prompt as
    it was, which is the correct behaviour for a genuinely first-time alert.
    """
    scope_refs = {item.scope_ref for item in delivery.items if item.scope_ref}
    if not scope_refs:
        return []

    matching_items = (
        select(AlertDeliveryItem.delivery_id)
        .where(
            AlertDeliveryItem.delivery_id == AlertDelivery.id,
            AlertDeliveryItem.scope_ref.in_(scope_refs),
        )
        .exists()
    )
    previous = (
        session.execute(
            select(AlertDelivery)
            .where(
                AlertDelivery.rule_id == delivery.rule_id,
                AlertDelivery.id != delivery.id,
                AlertDelivery.status == AlertDeliveryStatus.sent.value,
                AlertDelivery.sent_at.is_not(None),
                AlertDelivery.sent_at >= now - _AI_HISTORY_WINDOW,
                matching_items,
            )
            .order_by(AlertDelivery.sent_at.desc())
            .limit(_AI_HISTORY_MAX_DELIVERIES)
        )
        .scalars()
        .all()
    )

    lines: list[str] = []
    for past in previous:
        sent_at = past.sent_at
        if sent_at is None:
            continue
        # SQLite hands back naive datetimes where PostgreSQL is tz-aware; the
        # subtraction below would raise on the mix.
        sent_at = to_utc(sent_at)
        snapshot = past.payload_snapshot if isinstance(past.payload_snapshot, dict) else {}
        said = str(snapshot.get("ai_explanation") or "").strip()
        scopes = ", ".join(sorted({item.scope_name for item in past.items if item.scope_name})[:4])
        line = f"- {_describe_age(now - sent_at)} ({sent_at:%Y-%m-%d %H:%M} UTC)"
        if scopes:
            line += f", about {scopes}"
        if said:
            head = said[:_AI_HISTORY_EXPLANATION_CHARS]
            if len(said) > _AI_HISTORY_EXPLANATION_CHARS:
                head += "…"
            line += f'. You already told them: "{head}"'
        else:
            line += ". (no AI note was attached that time)"
        lines.append(line)
    return lines


def _build_ai_explanation(
    delivery: AlertDelivery,
    *,
    scan_name: str,
    project_name: str,
    item_context_cache: dict[uuid.UUID, tuple[str, ...]],
    session: Session | None = None,
    now: datetime | None = None,
    max_items: int = _AI_EXPLANATION_MAX_ITEMS,
    project_timezone: str | None = None,
) -> str | None:
    """LLM summary of the delivery's items, or None when AI is off or fails.

    Reuses the (sparkline, top_movers) pairs already built for template
    rendering — no extra DB queries. Failure here must never block the alert,
    so any error degrades to None.

    Bucket times are written in the project's zone, the zone the digest's lines
    and window use: a note saying "at 14:00" about a UTC bucket sat under lines
    reading 17:00.
    """
    # The project's organization's AI (F20 PR9), read from the database: the
    # worker has no request org. Unknown project or unreadable settings -> AI
    # off, never the operator's key (critique #19).
    ai_config = app_settings_service.get_ai_config_for_project_sync(session, delivery.project_id)
    zone = resolve_timezone(project_timezone)
    lines: list[str] = [
        f"Project: {project_name}",
        f"Scan: {scan_name}",
        f"Times are in {zone.key}.",
        "Alert items:",
    ]
    # The correlation id cannot answer "did this co-fire?". It is the inbox
    # handle, every item carries one, and it is keyed per SCOPE — so counting
    # group members finds exactly one member for every item and the tag would
    # silently never appear again. Peers are counted inside this delivery
    # instead, on the pair that makes co-firing mean something: one bucket, one
    # direction.
    cofiring_sizes: Counter[tuple[datetime, str]] = Counter(
        (item.bucket, item.direction) for item in delivery.items
    )
    for item in delivery.items[:max_items]:
        sparkline, top_movers, attribution = _unpack_item_context(
            item_context_cache.get(item.id, ())
        )
        # Whether this incident was delivered before, from the item's own
        # snapshot. Without it the model read a months-old daily pattern as
        # something that broke this morning.
        prior = history_clause(item, zone)
        if item.scope_type == SCOPE_RELEASE_REGRESSION:
            # Same basis clause as the rendered message. Without it the model
            # writes the note from "observed 345 vs expected 715.7" alone and
            # re-teaches the raw-count reading the message line just removed.
            lines.append(
                f"- [release regression] {item.scope_name}: "
                f"{release_regression_basis(_drift_facts(item))}; observed "
                f"{plain_alert_number(item.actual_count)} vs adoption-adjusted "
                f"expected {plain_alert_number(item.expected_count)}{prior}"
            )
            continue
        if item.scope_type == SCOPE_SOURCE_FRESHNESS:
            # A delay, not a volume move: quoting "actual 7 vs expected 3" as
            # counts would have the model explain a traffic drop that is really
            # a late warehouse load.
            lines.append(f"- [source freshness] {source_freshness_line(_drift_facts(item))}{prior}")
            continue
        if item.scope_type == SCOPE_LIFECYCLE:
            # A catalog-lifecycle fact (GH #258), not a volume move against a
            # baseline: "actual 1240 vs expected 0" would read as a spike.
            lines.append(f"- [event lifecycle] {lifecycle_line(_drift_facts(item))}{prior}")
            continue
        if item.scope_type == SCOPE_PROPERTY_DRIFT:
            # A plan-versus-data fact (F23), not a volume move: the presence
            # rates ride actual/expected only for the audit row.
            lines.append(
                f"- [property drift] {item.scope_name}: "
                f"{property_drift_line(_drift_facts(item))}{prior}"
            )
            continue
        if item.scope_type in {"schema", "distribution"}:
            drift_bits = " ".join(
                part
                for part in (
                    item.drift_type or "",
                    f"field={item.drift_field}" if item.drift_field else "",
                    f"sample={item.sample_value}" if item.sample_value else "",
                )
                if part
            )
            lines.append(f"- [{item.scope_type} drift] {item.scope_name}: {drift_bits}{prior}")
            continue
        if item.scope_type == SCOPE_VARIABLE_VALUE_DRIFT:
            # Values a variable had not taken before, not a volume move: its
            # "actual" is how many there are, against an expected 0.
            observed = f" observed {item.sample_value}" if item.sample_value else ""
            lines.append(
                f"- [value drift] {item.scope_name}: ${{{item.drift_field}}}{observed}{prior}"
            )
            continue
        # "no baseline" rather than "+0%" for a zero-expected item: the note the
        # model writes from this prompt is what the reader receives, and "+0%"
        # reads as "nothing moved" for the one class where everything did.
        line = (
            f"- [{item.scope_type}] {item.scope_name}: {item.direction}, "
            f"actual {item.actual_count} vs expected {item.expected_count} "
            f"({format_percent_delta(item.percent_delta, item.expected_count, spec='+.0f')}), "
            f"bucket {_prompt_time(item.bucket, zone)}"
        )
        if sparkline:
            line += f", recent trend (old→new): {sparkline}"
        if attribution:
            # The stored detection-time decomposition, the same sentence the
            # message line carries — so the note cannot credit a different
            # dimension than the alert body does.
            line += f", attribution: {attribution}"
        if top_movers:
            line += f", top movers: {top_movers}"
        line += prior
        if cofiring_sizes.get((item.bucket, item.direction), 0) > 1:
            line += " [co-fired with other items]"
        lines.append(line)
    # Over EVERY item, not the capped list above: a pattern is a fact about the
    # window, and its second half may sit past the cap.
    lines.extend(_ai_window_patterns(delivery.items, zone))
    # The stream each item belongs to, and what recurring items mean: the two
    # facts that keep the note from calling routine noise one common failure.
    lines.extend(grounding_lines(session, delivery.scan_config_id, delivery.items, zone))
    # What was already said about these scopes, so a recurring drift reads as
    # "still going, now worse" instead of the same paragraph again.
    # Best-effort: a history lookup must never cost the reader their alert.
    if session is not None:
        try:
            history = _recent_alert_history(session, delivery, now=now or datetime.now(UTC))
        except Exception:  # noqa: BLE001
            logger.warning("Alert history lookup for the AI explanation failed", exc_info=True)
            history = []
        if history:
            lines.append("")
            lines.append(
                "Previously sent by this rule for these same scopes (most recent first). "
                "Say what has CHANGED since; do not repeat what the reader already read:"
            )
            lines.extend(history)
    try:
        raw = llm_service.complete(
            ai_config.alert_explanation_system_prompt,
            "\n".join(lines),
            max_tokens=_AI_EXPLANATION_MAX_TOKENS,
            temperature=0.3,
            config=ai_config,
        )
    except Exception:  # noqa: BLE001
        logger.warning("AI explanation generation failed", exc_info=True)
        return None
    if raw is None:
        return None
    explanation = raw.strip()
    return explanation or None


def _append_ai_explanation(text: str, explanation: str, message_format: str) -> str:
    """``text`` with the AI note, above the footer when it ends with one.

    The footer closes the default messages; a note after it would make it a
    line in the middle.
    """
    note = f"\n\nAI: {escape_alert_value(explanation, message_format)}"
    footer = footer_suffix(message_format)
    if text.endswith(footer):
        return text.removesuffix(footer) + note + footer
    return text + note


def _footer_on_last_part(
    parts: list[tuple[str, list[AlertDeliveryItem]]], message_format: str
) -> list[tuple[str, list[AlertDeliveryItem]]]:
    """``parts`` with the footer kept on the last message only.

    Every part renders the whole default template, footer included; read in a
    row, one explanation of what tripl is is enough. Removing it only shortens
    a part, so each still clears the ceiling it was measured against.
    """
    footer = footer_suffix(message_format)
    return [(text.removesuffix(footer), items) for text, items in parts[:-1]] + parts[-1:]


def _build_email_subject(
    *,
    template: str | None,
    rule: AlertRule,
    project: Project | None,
    matched_count: int,
    destination: AlertDestination,
    message_format: str,
    rule_name_override: str | None = None,
) -> str:
    """Render the subject template. Falls back to a sensible default.

    ``rule_name_override`` exists for the scheduled digest, where one email
    carries several rules and no single ``rule.name`` is the truth. It is a
    parameter rather than an assignment to ``rule.name`` on purpose: the
    AlertRule the sender loaded is a live ORM object in the session's identity
    map, so writing to it would be flushed by the next commit and would
    permanently rename the operator's rule — from a subject line.
    """
    name = rule_name_override or rule.name
    if template is None:
        prefix = project.name if project else "tripl"
        return single_line(f"[{prefix}] {name} — {matched_count} alert(s)")
    variables = {
        "project_name": escape_alert_value(project.name if project else "", message_format),
        "project_slug": escape_alert_value(project.slug if project else "", message_format),
        "org_slug": escape_alert_value(_org_slug_of(project), message_format),
        "rule_name": escape_alert_value(name, message_format),
        "destination_name": escape_alert_value(destination.name, message_format),
        "matched_count": escape_alert_value(matched_count, message_format),
    }
    rendered = render_alert_template(
        template,
        AlertTemplateContext(variables=variables, message_format=ALERT_MESSAGE_FORMAT_PLAIN),
    ).strip()
    # Subject MUST be single-line — strip any newline injection that snuck in.
    return rendered.replace("\r", " ").replace("\n", " ") or single_line(name)


def _build_jira_adf_body(text: str) -> dict[str, object]:
    """Render plain text as Atlassian Document Format (ADF).

    One paragraph per non-empty line is enough for the alert message — we don't
    need the full rich tree, just a structure Jira will accept and display as a
    multi-line ticket body.
    """
    paragraphs: list[dict[str, object]] = []
    for line in text.splitlines():
        if not line:
            paragraphs.append({"type": "paragraph", "content": []})
            continue
        paragraphs.append(
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": line}],
            }
        )
    if not paragraphs:
        paragraphs.append({"type": "paragraph", "content": []})
    return {"type": "doc", "version": 1, "content": paragraphs}


def single_line(value: str) -> str:
    """Fold any line break (and runs of whitespace) into single spaces.

    Rule and project names are validated with ``strip()`` only, so an inner
    newline is legal — and an email ``Subject`` or a Jira summary carrying one is
    refused outright (``EmailMessage`` raises), failing every delivery of that
    rule on every retry.
    """
    return " ".join(value.split())


def _build_ticket_subject(
    *,
    rule: AlertRule,
    project: Project | None,
    matched_count: int,
) -> str:
    """Single-line summary for Jira / Linear titles. Matches the email subject
    default so all three ticket-style channels stay consistent."""
    prefix = project.name if project else "tripl"
    return single_line(f"[{prefix}] {rule.name} — {matched_count} alert(s)")


def _is_telegram_markdown_parse_error(error: Exception) -> bool:
    message = str(error).lower()
    return "can't parse entities" in message or "can't find end of" in message


def _is_telegram_message_too_long_error(error: Exception) -> bool:
    """True for Telegram's over-4096 rejection.

    ``_post_json`` turns the HTTPError into ValueError("HTTP 400 from <url>:
    Bad Request: message is too long"), which
    :func:`_is_telegram_markdown_parse_error` correctly does not match — it is
    not a parse failure, and re-rendering as plain text makes a long message
    longer, not shorter.

    Since :func:`split_telegram_messages` measures each message as Telegram
    counts it, this can now only mean one alert item is longer than 4096 units
    on its own — nothing a smaller budget could fix. It is matched so the
    sender can say that in the delivery's error, instead of leaving the raw
    HTTP 400 in the Inbox.
    """
    return "message is too long" in str(error).lower()


def _webhook_item_payload(item: AlertDeliveryItem) -> dict[str, object]:
    """One matched item as outbound JSON.

    ``percent_delta`` is ``null`` — not ``0.0`` — when there was no baseline to
    divide by. The stored column is NOT NULL and holds the ``0.0`` placeholder,
    but shipping that placeholder made the payload say "no change" about the one
    class of anomaly that moved the most, and a consumer writing the obvious
    ``percent_delta > threshold`` had no way to tell the two apart.
    ``expected_count: 0`` still travels beside it as
    corroboration; it is no longer the only thing standing between a consumer
    and a wrong number.

    On a digest item ``bucket`` and the numbers are the incident's PEAK
    (``alert_flush._rehydrate``), so the span travels beside them: without it
    a consumer reading ``bucket`` as the latest reading got an earlier hour
    with nothing to say why. ``span_from`` / ``span_to`` are the latest run's
    first and last bucket, ``anomalous_buckets`` and ``episodes`` count the
    window's anomalous buckets and separate runs; all ``null`` on an immediate
    delivery, which is one bucket.
    """
    span_from, span_to = item_span(item)
    return {
        "scope_type": item.scope_type,
        "scope_ref": item.scope_ref,
        "scope_name": item.scope_name,
        "direction": item.direction,
        "actual_count": item.actual_count,
        "expected_count": item.expected_count,
        "absolute_delta": item.absolute_delta,
        "percent_delta": percent_delta_or_none(item.percent_delta, item.expected_count),
        "bucket": item.bucket.isoformat() if item.bucket else None,
        "span_from": span_from.isoformat() if span_from else None,
        "span_to": span_to.isoformat() if span_to else None,
        "anomalous_buckets": getattr(item, "anomalous_buckets", None),
        "episodes": getattr(item, "episodes", None),
        "details_url": item.details_path,
        "monitoring_url": item.monitoring_path,
        "drift_field": item.drift_field,
        "drift_type": item.drift_type,
        "sample_value": item.sample_value,
    }


def _build_webhook_payload(
    delivery: AlertDelivery,
    *,
    destination: AlertDestination,
    rule: AlertRule,
    scan_name: str,
    project: Project | None,
    message: str,
) -> dict[str, object]:
    """Structured JSON body so downstream automation (Zapier/n8n/etc.) can parse
    individual fields without scraping the rendered ``message`` text."""
    return {
        "project": {
            "name": project.name if project else None,
            "slug": project.slug if project else None,
        },
        "destination": {"id": str(destination.id), "name": destination.name},
        "rule": {"id": str(rule.id), "name": rule.name},
        "scan": {"id": str(delivery.scan_config_id), "name": scan_name},
        "matched_count": delivery.matched_count,
        "message": message,
        "items": [_webhook_item_payload(item) for item in delivery.items],
    }


def _plan_digest_link_lines(session: Session, project: Project) -> list[str]:
    """``["Open the project: <url>"]``, or nothing on an instance without a base URL.

    The weekly summary is plain text to Slack and email, and both turn a bare
    URL into a link. An unconfigured ``app_base_url`` is ``""``, and a relative
    path is no use outside the app, so the line is left out rather than printed
    broken.
    """
    base_url = app_settings_service.get_runtime_config_sync(session).app_base_url
    org_slug = _org_slug_of(project, session)
    if not base_url or not org_slug:
        return []
    return [f"Open the project: {project_url(org_slug, project.slug, base_url=base_url)}"]


def _build_plan_digest_message(
    session: Session,
    *,
    project: Project,
    now: datetime,
) -> str:
    window_from = now - timedelta(days=DIGEST_WINDOW_DAYS)
    dead_cutoff = now - timedelta(days=DEAD_EVENT_DAYS)

    # Event counts are scoped to the MAIN plan branch, mirroring the API read
    # paths (resolve_branch_id): an open working branch deep-copies every event
    # row, so an unscoped count reports each event once per branch.
    main_branch_id = plan_scope.main_branch_id(session, project.id)

    schema_drifts = session.execute(
        select(func.count(SchemaDrift.id))
        .join(EventType, EventType.id == SchemaDrift.event_type_id)
        .where(
            EventType.project_id == project.id,
            SchemaDrift.detected_at >= window_from,
            *active_drift_clauses(SchemaDrift, now),
        )
    ).scalar_one()
    # Catalog metric anomalies are project-global: ``metric``-scope rows carry a
    # NULL ``scan_config_id`` by design (models/metric_anomaly.py) and are keyed
    # purely by ``scope_ref`` = str(metric_definition_id), so an inner join on
    # ScanConfig drops every one of them. That is how a week of nothing but
    # catalog-metric anomalies used to read "Metric anomalies: 0" with no Top
    # anomalies section at all. Resolve the project's metrics once
    # here, outside both statements below, and reuse the result for the count, the
    # top-5 filter and the top-5 labels. ``display_name`` rather than ``name``
    # because that is what alerting already calls a metric everywhere else
    # (worker/tasks/metrics/alert_payload._build_alert_scope_names).
    metric_display_names = {
        str(metric_id): display_name
        for metric_id, display_name in session.execute(
            select(MetricDefinition.id, MetricDefinition.display_name).where(
                MetricDefinition.project_id == project.id
            )
        ).all()
    }
    # Project scoping for anomalies, in the shape detection_reset_service already
    # uses (and the rule simulator reaches with a second query): the scan config
    # when there is one, the owning MetricDefinition when there is not. A
    # metric-scope row's ScanConfig columns are all NULL under the outer join, so
    # the first arm can never match one and the second arm can never admit a
    # scan-backed row. A project with no catalog metrics keeps the original single
    # predicate rather than an empty IN, and the left join then admits exactly the
    # rows the inner join did, because a NULL scan_config_id satisfies neither.
    anomaly_project_scope = (
        or_(
            ScanConfig.project_id == project.id,
            and_(
                MetricAnomaly.scan_config_id.is_(None),
                MetricAnomaly.scope_type == SCOPE_METRIC,
                MetricAnomaly.scope_ref.in_(list(metric_display_names)),
            ),
        )
        if metric_display_names
        else ScanConfig.project_id == project.id
    )
    metric_anomalies = session.execute(
        select(func.count(MetricAnomaly.id))
        .outerjoin(ScanConfig, ScanConfig.id == MetricAnomaly.scan_config_id)
        .where(anomaly_project_scope, MetricAnomaly.bucket >= window_from)
    ).scalar_one()
    distribution_drifts = session.execute(
        select(func.count(DistributionDrift.id))
        .join(ScanConfig, ScanConfig.id == DistributionDrift.scan_config_id)
        .where(
            ScanConfig.project_id == project.id,
            DistributionDrift.bucket >= window_from,
            DistributionDrift.band == DistributionDriftBand.significant.value,
        )
    ).scalar_one()
    total_events = session.execute(
        select(func.count(Event.id)).where(
            Event.project_id == project.id,
            Event.branch_id == main_branch_id,
            Event.status != "archived",
        )
    ).scalar_one()
    live_events = session.execute(
        select(func.count(Event.id)).where(
            Event.project_id == project.id,
            Event.branch_id == main_branch_id,
            Event.status != "archived",
            Event.last_seen_at.is_not(None),
        )
    ).scalar_one()
    # The same events Govern -> Reconciliation -> Missing events lists
    # (``core.dead_events``), so the number mailed here is the page's count.
    dead_events = session.execute(
        select(func.count(Event.id)).where(
            Event.project_id == project.id,
            Event.branch_id == main_branch_id,
            dead_event_clause(dead_cutoff),
        )
    ).scalar_one()
    sunset_overdue = session.execute(
        select(func.count(LifecycleFinding.id)).where(*_sunset_overdue_scope(project.id, now))
    ).scalar_one()

    top_rows = session.execute(
        select(MetricAnomaly, ScanConfig.name)
        .outerjoin(ScanConfig, ScanConfig.id == MetricAnomaly.scan_config_id)
        .where(anomaly_project_scope, MetricAnomaly.bucket >= window_from)
        .order_by(MetricAnomaly.bucket.desc(), func.abs(MetricAnomaly.z_score).desc())
        .limit(5)
    ).all()
    top_lines = []
    for anomaly, scan_name in top_rows:
        # The only rows the WHERE above admits without a scan config are the
        # catalog-metric ones, and they have no scan whose name could open the
        # line — the series belongs to the project, not to a scan. Without a
        # substitution the outer join's NULL would print the literal "None"
        # followed by a bare metric uuid. "catalog" reads with the scope type
        # that follows it ("catalog metric:Signup conversion") and keeps the
        # column shape every other line has. The lookup cannot miss, since the
        # same mapping is what let the row through the filter.
        source = "catalog" if scan_name is None else scan_name
        scope_label = (
            metric_display_names.get(anomaly.scope_ref, anomaly.scope_ref)
            if scan_name is None
            else anomaly.scope_ref
        )
        # No ``z=``: the score only breaks ties between buckets, and a reader who did not
        # set tripl up cannot read it, and actual against expected says the same.
        top_lines.append(
            f"- {source} {anomaly.scope_type}:{scope_label} "
            f"{anomaly.direction} actual={anomaly.actual_count} "
            f"expected={anomaly.expected_count:.1f}"
        )

    coverage = (live_events / total_events * 100) if total_events else 0.0
    # The first lines say what this message is FOR, because a weekly digest in
    # the same channel as the alerts otherwise reads as one more alert to act on.
    # The title itself stays: the email subject (``DIGEST_SUBJECT_TITLE``) says
    # "Weekly tripl digest", and a mail filter may match on it.
    lines = [
        f"Weekly tripl digest for {project.name}",
        "For reading: anything urgent arrives as a separate alert.",
        *_plan_digest_link_lines(session, project),
        f"Window: last {DIGEST_WINDOW_DAYS} days",
        "",
        f"- Active schema drifts: {schema_drifts}",
        f"- Metric anomalies: {metric_anomalies}",
        f"- Significant distribution drifts: {distribution_drifts}",
        f"- Live coverage: {live_events}/{total_events} events ({coverage:.1f}%)",
        f"- Missing events (implemented or live, no data): {dead_events}",
        f"- Deprecated events still receiving data: {sunset_overdue}",
    ]
    # Plan health (F15): read from the daily snapshot, omitted when none is fresh.
    lines.extend(_health_digest_lines(session, project.id, now))
    if top_lines:
        lines.extend(["", "Top anomalies:", *top_lines])
    return "\n".join(lines)


def _sunset_overdue_scope(project_id: uuid.UUID, now: datetime) -> tuple[ColumnElement[bool], ...]:
    """The project's open ``sunset_overdue`` findings, each joined to its event.

    The sunset watch (``tasks.lifecycle``) is the one definition of "a deprecated
    event still receiving data": past its ``sunset_at``, with volume in the last
    24 hours. The weekly digest's counter and the daily sunset alert both read
    its open findings through this, so they agree with each other and with the
    catalog chip, the health score and the Lifecycle alert family, and an event
    whose data stops leaves all of them when the next sweep resolves its finding.
    They used to test ``last_seen_at > sunset_at`` themselves, which can never
    stop holding (``last_seen_at`` only moves forward), so the alert kept naming
    an event every day after the rest of the product called it fixed.

    No branch predicate: the sweep only judges MAIN-branch events, so a working
    branch's copy of an event never has a finding. The event-side terms guard a
    finding the plan has moved past since the sweep ran (the event retired, its
    sunset cleared or pushed out): neither message names it, and the next sweep
    resolves it.
    """
    return (
        LifecycleFinding.project_id == project_id,
        LifecycleFinding.kind == LifecycleFindingKind.sunset_overdue.value,
        LifecycleFinding.resolved_at.is_(None),
        Event.id == LifecycleFinding.event_id,
        Event.status == EventStatus.deprecated,
        Event.sunset_at.is_not(None),
        Event.sunset_at <= now,
    )


def _build_sunset_alert_message(
    session: Session,
    *,
    project: Project,
    now: datetime,
) -> str | None:
    """Return a plaintext alert message when deprecated events are still
    receiving data past their sunset_at, or None when there are none.

    This message is the digest's "Deprecated events still receiving data" line
    expanded into named events, each with its sunset date and the volume the
    sunset watch measured over the last 24 hours. Both read the same open
    findings (:func:`_sunset_overdue_scope`), so ``Count:`` always equals the
    digest's number for the same project.

    The named list is capped and ``Count:`` is not. The count is its own
    COUNT(*) over the same scope, so it stays the true total however long the
    list runs; the lines under it are a capped page of what that counted,
    because this message goes out daily to real destinations and the argument
    for its cap is with the constant. When the cap bites, the message ends in an
    "… and N more not shown" tail: a silently shortened list reads exactly like a
    complete one, and the list IS the work item.
    """
    overdue_scope = _sunset_overdue_scope(project.id, now)
    total = session.execute(
        select(func.count(LifecycleFinding.id)).where(*overdue_scope)
    ).scalar_one()

    if not total:
        return None

    overdue_events = session.execute(
        select(Event.name, Event.sunset_at, LifecycleFinding.volume_24h)
        .where(*overdue_scope)
        .order_by(Event.name, Event.id)
        .limit(_SUNSET_ALERT_MAX_EVENTS)
    ).all()

    lines = [
        f"Deprecated events still receiving data after sunset — {project.name}",
        f"Count: {total}",
        "",
    ]
    for name, sunset_at, volume_24h in overdue_events:
        received = "" if volume_24h is None else f", {volume_24h:,} events in the last 24 hours"
        lines.append(f"- {name} (sunset {sunset_at:%Y-%m-%d}{received})")
    not_shown = total - len(overdue_events)
    if not_shown:
        lines.append(
            f"… and {not_shown} more not shown "
            f"(this list is the first {len(overdue_events)} by name)"
        )
    return "\n".join(lines)
