"""Message-building, AI explanation, and digest formatting helpers for alerts.

Loads per-item context from the database, optionally calls ``llm_service`` for
AI notes, and renders channel payloads without touching the job queue or
destination egress.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from html import unescape

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, object_session
from sqlalchemy.sql.elements import ColumnElement

from tripl.alert_templates import (
    ALERT_MESSAGE_FORMAT_PLAIN,
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
    PROJECT_WIDE_SCAN_LABEL,
    AlertTemplateContext,
    alert_scope_label,
    drift_statement,
    escape_alert_value,
    footer_suffix,
    format_alert_bold,
    format_percent_delta,
    get_default_message_template,
    get_digest_message_template,
    normalize_message_template,
    percent_delta_or_none,
    plain_alert_number,
    release_regression_basis,
    render_alert_template,
    render_footer_line,
    scope_has_direction,
)
from tripl.alert_timeline import (
    CatchUp,
    SharedSpike,
    bucket_clock,
    find_catch_ups,
    find_shared_spikes,
    item_span,
)
from tripl.alerting_matching import (
    SCOPE_LIFECYCLE,
    SCOPE_METRIC,
    SCOPE_RELEASE_REGRESSION,
    SCOPE_SOURCE_FRESHNESS,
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
from tripl.outbound.smtp import single_line
from tripl.services.ai import llm_service
from tripl.services.alerting.alert_owner_routing import (
    display_name,
    owned_scope_of,
    resolve_owners_sync,
)
from tripl.services.alerting.alerting_rendering import (
    ItemFacts,
    build_items_text,
    digest_headline,
    drift_facts,
    resolve_bucket_intervals,
)
from tripl.services.alerting.attribution_text import attribution_line_for_scope
from tripl.services.alerting.candidates import build_alert_scope_names, load_metric_units
from tripl.services.projects.project_access import project_member_clause
from tripl.services.projects.project_links import project_org_slugs_sync, project_url
from tripl.services.settings import app_settings_service
from tripl.worker.tasks.alerts_ai_grounding import grounding_lines, history_clause
from tripl.worker.tasks.alerts_health_digest import _health_digest_lines

logger = logging.getLogger(__name__)

DIGEST_WINDOW_DAYS = 7

# Cap on the events the daily sunset alert names; ``Count:`` is always the full
# ``COUNT(*)``. 50 lines of ``String(500)`` names stay under 29k characters, below
# Slack's 40,000 limit. With a higher cap ``outbound.channels._fit_slack_text``
# can cut the list and the tail that says how many events are not shown.
# Escaping can still grow a message past the limit, and that function shortens it.
_SUNSET_ALERT_MAX_EVENTS = 50

_AI_EXPLANATION_MAX_ITEMS = 10

# A digest is one delivery covering a whole window, so the immediate path's cap
# would write the note from the first ten of twenty-four items and say nothing
# about the rest — the note would confidently describe less than half the
# morning. Bounded rather than unbounded because the prompt is one LLM
# round-trip inside the send task.
DIGEST_AI_EXPLANATION_MAX_ITEMS = 40
_AI_EXPLANATION_MAX_TOKENS = 250

# Findings about a source or a catalog entry, neither a volume move nor a drift.
_STATUS_SCOPES = frozenset({SCOPE_SOURCE_FRESHNESS, SCOPE_LIFECYCLE})

# Include recent sent deliveries for the same scopes so recurring alerts report
# what changed instead of repeating the same explanation.
_AI_HISTORY_MAX_DELIVERIES = 3
_AI_HISTORY_WINDOW = timedelta(days=7)
# Keep a bounded excerpt per prior note so history does not crowd out current items.
_AI_HISTORY_EXPLANATION_CHARS = 320

# Telegram rejects messages over 4096 UTF-16 code units with HTTP 400. Split by
# rendered length rather than item count because per-item length varies widely.
TELEGRAM_MESSAGE_MAX_CHARS = 4096


def telegram_message_length(text: str) -> int:
    """Return length of ``text`` in UTF-16 code units as Telegram counts it.

    Non-BMP characters (such as emoji) count as 2 units rather than 1 code point.
    """
    return len(text.encode("utf-16-le")) // 2


# Markup Telegram parses away before it counts: a tag pair, and the HTML
# entities the escaper produces. Anchored deliberately at a tag-shaped token
# rather than anything greedier, so a literal "<" that survived escaping (it
# cannot, but the length budget must not depend on that) is still counted.
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
# Match escaped pairs before the closing delimiter because MarkdownV2 escapes
# ``]`` and ``)`` inside link labels and URLs.
_MARKDOWNV2_LINK_RE = re.compile(
    r"\[((?:\\.|[^\]\\])*)\]\((?:\\.|[^)\\])*\)",
    re.DOTALL,
)
_MARKDOWNV2_ESCAPE_RE = re.compile(r"\\(.)", re.DOTALL)


def telegram_visible_length(text: str, message_format: str) -> int:
    """Return Telegram's post-entity UTF-16 length for ``text``.

    Telegram enforces the 4096-unit limit on visible text after stripping HTML
    tags and MarkdownV2 link URLs, not on raw wire characters.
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


_NO_FACTS = ItemFacts()


@dataclass(frozen=True, slots=True)
class RenderRequest:
    """Everything a delivery's text is made of, read once by :func:`build_render_request`.

    Rendering, splitting and the plain-text fallback are functions of this, a
    message format and a subset of the items; none of them reads the database.
    """

    delivery: AlertDelivery
    destination: AlertDestination
    rule: AlertRule
    scan_name: str | None
    project: Project | None
    org_slug: str = ""
    # The compact grouped layout, from the flag the dispatcher stamped on the
    # snapshot: the destination's cadence may have changed since.
    digest: bool = False
    facts: Mapping[uuid.UUID, ItemFacts] = field(default_factory=dict)

    @property
    def scan_label(self) -> str:
        return self.scan_name or PROJECT_WIDE_SCAN_LABEL

    @property
    def message_format(self) -> str:
        return self.rule.message_format or ALERT_MESSAGE_FORMAT_PLAIN

    @property
    def project_timezone(self) -> str | None:
        return self.project.timezone if self.project else None


def build_render_request(
    session: Session,
    delivery: AlertDelivery,
    *,
    destination: AlertDestination,
    rule: AlertRule,
    scan_config: ScanConfig | None,
    project: Project | None,
) -> RenderRequest:
    snapshot = delivery.payload_snapshot
    digest = isinstance(snapshot, dict) and bool(snapshot.get("digest"))
    items_template = normalize_message_template(rule.items_template)
    # Owners are looked up only for a template that prints the sentence naming
    # them: the immediate defaults do, the digest's do not.
    names_owners = not digest if items_template is None else "summary_sentence" in items_template
    return RenderRequest(
        delivery=delivery,
        destination=destination,
        rule=rule,
        scan_name=scan_config.name if scan_config is not None else None,
        project=project,
        org_slug=_org_slug_of(project, session),
        digest=digest,
        facts=load_item_facts(
            session,
            list(delivery.items),
            scan_config_id=delivery.scan_config_id,
            scan_interval=scan_config.interval if scan_config is not None else None,
            owners_project_id=delivery.project_id if names_owners else None,
        ),
    )


def load_item_facts(
    session: Session,
    items: list[AlertDeliveryItem],
    *,
    scan_config_id: uuid.UUID | None,
    scan_interval: str | None,
    owners_project_id: uuid.UUID | None = None,
) -> dict[uuid.UUID, ItemFacts]:
    """The facts of each item, by item id. Without ``owners_project_id`` no owner is named."""
    metric_refs = {item.scope_ref for item in items if item.scope_type == SCOPE_METRIC}
    metric_units = load_metric_units(session, metric_refs) if metric_refs else {}
    intervals = resolve_bucket_intervals(session, items, scan_interval)
    owners = (
        _resolve_item_owners(session, owners_project_id, items)
        if owners_project_id is not None
        else {}
    )
    facts: dict[uuid.UUID, ItemFacts] = {}
    for item in items:
        sparkline, top_movers = _load_item_trend(session, scan_config_id, item)
        facts[item.id] = ItemFacts(
            sparkline=sparkline,
            top_movers=top_movers,
            attribution=_load_item_attribution(session, scan_config_id, item),
            owners=owners.get(item.id, ()),
            metric_unit=(
                metric_units.get(item.scope_ref) if item.scope_type == SCOPE_METRIC else None
            ),
            bucket_interval=intervals.get(item.id),
        )
    return facts


# Only volume scopes store detection-time attribution rows.
_ATTRIBUTION_SCOPES = frozenset({SCOPE_PROJECT_TOTAL, SCOPE_EVENT_TYPE, SCOPE_EVENT})


def _resolve_item_owners(
    session: Session, project_id: uuid.UUID, items: list[AlertDeliveryItem]
) -> dict[uuid.UUID, tuple[str, ...]]:
    """Return owner display names per item id for ``${summary_sentence}``.

    Prefers the owner set on the event itself, then the owners
    ``alert_owner_routing`` resolves. Both name current project members only.
    Returns ``{}`` on error so the alert still goes out.
    """
    try:
        with session.no_autoflush:
            owners = resolve_owners_sync(
                session, project_id, [owned_scope_of(item) for item in items]
            )
            event_owner = _event_owner_names(session, project_id, items)
    except Exception:
        logger.warning("Failed to resolve the alert item owners", exc_info=True)
        return {}
    return {
        item.id: (
            (event_owner[event_id],)
            if (event_id := _item_event_id(item)) in event_owner
            else tuple(contact.name for contact in contacts)
        )
        for item, contacts in zip(items, owners, strict=True)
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


def _load_item_trend(
    session: Session, scan_config_id: uuid.UUID | None, item: AlertDeliveryItem
) -> tuple[str, str]:
    """``(sparkline, top_movers)``, both empty when the read fails."""
    if scan_config_id is None:
        return "", ""
    try:
        return build_alert_item_context(
            session,
            scan_config_id=scan_config_id,
            scope_type=item.scope_type,
            scope_ref=item.scope_ref,
            bucket=item.bucket,
        )
    except Exception:
        logger.warning("Failed to build alert item context", exc_info=True)
        return "", ""


def _load_item_attribution(
    session: Session,
    scan_config_id: uuid.UUID | None,
    item: AlertDeliveryItem,
) -> str:
    """The stored attribution one-liner for a volume item, or ``""``.

    Read from ``metric_anomaly_attributions`` — the row the metrics worker wrote
    at detection time — so the alert quotes the same numbers as the Why panel.
    Best-effort like the sparkline: a failed read costs the line, not the alert.
    """
    if scan_config_id is None or item.scope_type not in _ATTRIBUTION_SCOPES:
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
    except Exception:
        logger.warning("Failed to load the alert item attribution", exc_info=True)
        return ""


_WINDOW_LABEL_SEPARATOR = " · "


def _join_window_label(window_label: str, part_label: str) -> str:
    """The window line, carrying the part marker when the digest needs one.

    Either half may be empty — a digest whose items all lost their bucket has no
    window, and the overwhelming majority of digests are one message and have no
    part — so this never leaves a dangling separator for the reader to wonder at.
    """
    return _WINDOW_LABEL_SEPARATOR.join(part for part in (window_label, part_label) if part)


def _org_slug_of(project: Project | None, session: Session | None = None) -> str:
    """Return ``${org_slug}`` for ``project``, or ``""`` when unavailable.

    Falls back to ``object_session(project)`` when the caller passes no session.
    """
    if project is None:
        return ""
    bound = session if session is not None else object_session(project)
    if bound is None:
        return ""
    return project_org_slugs_sync(bound, [project.id]).get(project.id, "")


def _render_delivery_message(
    request: RenderRequest,
    message_format: str,
    *,
    items: list[AlertDeliveryItem] | None = None,
    ai_explanation: str | None = None,
    part_label: str = "",
) -> str:
    """Render the delivery message in ``message_format`` for all or a subset of items.

    Digest ``${headline}`` and ``${window_label}`` summarize the full delivery
    across split parts, with ``part_label`` identifying the slice. A digest's AI
    note renders where its template puts ``${ai_explanation_block}``, by default
    above the item list. Any other message gets it after the body, above the
    footer when the text ends with one.
    """
    delivery, destination = request.delivery, request.destination
    rule, project, digest = request.rule, request.project, request.digest
    # Gated separately: a rule with a custom message template and the default
    # item template still gets the compact digest items. None: the defaults,
    # which ``build_items_text`` picks per item, since a drift has its own.
    message_template = normalize_message_template(rule.message_template)
    items_template = normalize_message_template(rule.items_template)
    rendered_items = delivery.items if items is None else items
    rendered_count = delivery.matched_count if items is None else len(items)
    summarised_items = list(delivery.items) if digest else rendered_items
    summarised_count = rendered_count if items is None else len(summarised_items)
    # From the whole digest too: whether a line's time carries a date follows
    # the window line, and every part shows that one.
    clock = bucket_clock(
        summarised_items,
        request.project_timezone,
        {item_id: facts.bucket_interval for item_id, facts in request.facts.items()},
    )

    variables = {
        "project_name": escape_alert_value(project.name if project else "", message_format),
        "project_slug": escape_alert_value(project.slug if project else "", message_format),
        "org_slug": escape_alert_value(request.org_slug, message_format),
        "channel": escape_alert_value(destination.type, message_format),
        "destination_name": escape_alert_value(destination.name, message_format),
        "rule_name": escape_alert_value(rule.name, message_format),
        "scan_name": escape_alert_value(request.scan_label, message_format),
        "matched_count": escape_alert_value(rendered_count, message_format),
        "items_count": escape_alert_value(rendered_count, message_format),
        "items_text": build_items_text(
            rendered_items,
            message_format=message_format,
            items_template=items_template,
            facts=request.facts,
            digest=digest,
            clock=clock,
            timeline_items=summarised_items,
            group_notes=items_template is None and message_template is None,
        ),
        # A deterministic summary line, computed here and never by the model.
        # It is what lands in the phone's notification preview, so it has to be
        # true on every delivery including the one where the LLM is off, times
        # out, or writes 230 characters of preamble before saying anything.
        "headline": escape_alert_value(
            digest_headline(summarised_items, summarised_count), message_format
        ),
        # Digest window and optional part marker (``2/3``); placed here instead
        # of the headline so phone previews stay focused on the summary.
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
            if digest and ai_explanation
            else ""
        ),
        "footer_line": render_footer_line(destination.type, message_format),
    }
    if message_template is None:
        message_template = (
            get_digest_message_template(message_format)
            if digest
            else get_default_message_template(message_format)
        )
    text = render_alert_template(
        message_template,
        AlertTemplateContext(variables=variables, message_format=message_format),
    ).rstrip()
    if ai_explanation and not digest:
        text = _append_ai_explanation(text, ai_explanation, message_format)
    return text


def split_telegram_messages(
    request: RenderRequest,
    message_format: str,
    *,
    message: str,
    items: list[AlertDeliveryItem] | None = None,
    ai_explanation: str | None = None,
    part_offset: int = 0,
    max_chars: int = TELEGRAM_MESSAGE_MAX_CHARS,
) -> list[tuple[str, list[AlertDeliveryItem]]]:
    """Pack ``items`` into Telegram messages fitting within ``max_chars`` UTF-16 units.

    AI explanation rides on the first part only; digest headers repeat with
    ``part_offset`` continuing numbering across retries. Never drops items: a
    single item exceeding ``max_chars`` is returned alone so Telegram rejects it.
    """
    digest = request.digest
    delivery_items = list(request.delivery.items) if items is None else items

    def render_part(
        part: list[AlertDeliveryItem], *, with_ai_note: bool, part_label: str = ""
    ) -> str:
        return _render_delivery_message(
            request,
            message_format,
            items=part,
            ai_explanation=ai_explanation if with_ai_note else None,
            part_label=part_label,
        )

    if len(delivery_items) <= 1 or telegram_visible_length(message, message_format) <= max_chars:
        if not (digest and part_offset):
            return [(message, list(delivery_items))]
        # A resumed digest needs its final marker even as one message; re-measure
        # with the marker and fall through to packing if the marker overflows.
        final_label = f"{part_offset + 1}/{part_offset + 1}"
        only_part = render_part(delivery_items, with_ai_note=True, part_label=final_label)
        if telegram_visible_length(only_part, message_format) <= max_chars:
            return [(only_part, list(delivery_items))]

    # Reserve room for the widest possible ``N/N`` marker before packing so
    # adding the real marker afterward cannot push any part over ``max_chars``.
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
# Without them the model tends to blame a release that no item shows. A shared
# spike alone also fits a campaign or a seasonal peak, so only one that follows a
# drop is offered as likely late data.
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
    """Build the prompt's late-data patterns block from ``alert_timeline``.

    Computed deterministically because LLMs struggle with timestamp math across
    many items; phrased as possible because real outages can look identical.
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
    """Return newest-first lines on what this rule recently sent about the same scopes.

    Matches by rule and ``scope_ref`` so unrelated scopes are never cited. Counts
    only ``sent`` deliveries because nobody read a failed one.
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
    request: RenderRequest,
    *,
    session: Session | None = None,
    now: datetime | None = None,
) -> str | None:
    """Generate an LLM summary of the delivery's items, or ``None`` if off or failing.

    Formats bucket times in the project's timezone to match rendered lines.
    Degrades to ``None`` on error so AI failures never block alert delivery.
    """
    delivery = request.delivery
    max_items = DIGEST_AI_EXPLANATION_MAX_ITEMS if request.digest else _AI_EXPLANATION_MAX_ITEMS
    # Use the project's organization AI config; unknown or unreadable settings
    # disable AI rather than falling back to operator keys.
    ai_config = app_settings_service.get_ai_config_for_project_sync(session, delivery.project_id)
    zone = resolve_timezone(request.project_timezone)
    lines: list[str] = [
        f"Project: {request.project.name if request.project else ''}",
        f"Scan: {request.scan_label}",
        f"Times are in {zone.key}.",
        "Alert items:",
    ]
    # Count co-firing items by (bucket, direction) inside this delivery. The
    # correlation id cannot be used: it is keyed per scope, so it never groups
    # different scopes.
    cofiring_sizes: Counter[tuple[datetime, str]] = Counter(
        (item.bucket, item.direction) for item in delivery.items
    )
    for item in delivery.items[:max_items]:
        facts = request.facts.get(item.id, _NO_FACTS)
        # Whether this incident was delivered before, from the item's own
        # snapshot. Without it the model presents a long-running pattern as a
        # new failure.
        prior = history_clause(item, zone)
        if item.scope_type == SCOPE_RELEASE_REGRESSION:
            # Same basis clause as the rendered message. Without it the model
            # writes the note from the raw observed and expected counts alone
            # and contradicts the message line.
            lines.append(
                f"- [release regression] {item.scope_name}: "
                f"{release_regression_basis(drift_facts(item))}; observed "
                f"{plain_alert_number(item.actual_count)} vs adoption-adjusted "
                f"expected {plain_alert_number(item.expected_count)}{prior}"
            )
            continue
        is_status = item.scope_type in _STATUS_SCOPES
        if is_status or not scope_has_direction(item.scope_type):
            # A delay, a catalog finding or a change of shape: its counts are not
            # a volume move, so the model reads the line's own statement. A
            # status statement names its subject itself.
            subject = "" if is_status else f"{item.scope_name}: "
            lines.append(
                f"- [{alert_scope_label(item.scope_type).lower()}] "
                f"{subject}{drift_statement(drift_facts(item))}{prior}"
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
        if facts.sparkline:
            line += f", recent trend (old→new): {facts.sparkline}"
        if facts.attribution:
            # The stored detection-time decomposition, the same sentence the
            # message line carries — so the note cannot credit a different
            # dimension than the alert body does.
            line += f", attribution: {facts.attribution}"
        if facts.top_movers:
            line += f", top movers: {facts.top_movers}"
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
        except Exception:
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
    except Exception:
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
    """Render the email subject template, falling back to the default format.

    ``rule_name_override`` avoids mutating ``rule.name`` on the live ORM object
    in session (which a later commit would persist) when a digest spans rules.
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
    """Return ``True`` for Telegram's over-4096 rejection.

    Matched separately from parse errors because plain fallback cannot shorten a
    message and ``split_telegram_messages`` leaves only oversized single items.
    """
    return "message is too long" in str(error).lower()


def _webhook_item_payload(item: AlertDeliveryItem) -> dict[str, object]:
    """Serialize one matched item as outbound webhook JSON.

    ``percent_delta`` is ``null`` when there is no baseline, not the stored
    ``0.0`` placeholder. On digest items ``bucket`` and the counts are the peak
    reading. ``span_from``/``span_to`` bound the latest run only, so the peak can
    fall outside them. The span, ``anomalous_buckets`` and ``episodes`` are
    ``null`` on an immediate delivery.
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
    scan_name: str | None,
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
        "scan": {
            "id": str(delivery.scan_config_id) if delivery.scan_config_id is not None else None,
            "name": scan_name,
        },
        "matched_count": delivery.matched_count,
        "message": message,
        "items": [_webhook_item_payload(item) for item in delivery.items],
    }


def _plan_digest_link_lines(session: Session, project: Project) -> list[str]:
    """Return ``["Open the project: <url>"]``, or ``[]`` when base URL is unset.

    Omits the line rather than printing a broken relative path in Slack or email.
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
    # Project-global ``metric`` anomalies have ``scan_config_id=NULL`` and are
    # keyed by ``scope_ref`` = ``str(metric_definition_id)``, so load the
    # project's metric ids here to include them alongside scan-backed rows.
    metric_display_names = {
        str(metric_id): display_name
        for metric_id, display_name in session.execute(
            select(MetricDefinition.id, MetricDefinition.display_name).where(
                MetricDefinition.project_id == project.id
            )
        ).all()
    }
    # Keep the outer join in both queries that use this: an inner join on
    # ``ScanConfig`` drops every catalog metric row, whose ``scan_config_id`` is
    # NULL. Scan-backed rows match by ``ScanConfig.project_id`` and metric rows by
    # ``scope_ref``. The metric arm is left out when the project has no metrics,
    # to avoid an empty ``IN``.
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
    # Matches Govern / Reconciliation / Missing events (``core.dead_events``).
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
    scope_names = build_alert_scope_names(session, [anomaly for anomaly, _ in top_rows])
    top_lines = []
    for anomaly, scan_name in top_rows:
        # A catalog-metric row has no scan to open the line with.
        source = "catalog" if scan_name is None else scan_name
        scope_label = scope_names[(anomaly.scope_type, anomaly.scope_ref)]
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
    # Plan health: read from the daily snapshot, omitted when none is fresh.
    lines.extend(_health_digest_lines(session, project.id, now))
    if top_lines:
        lines.extend(["", "Top anomalies:", *top_lines])
    return "\n".join(lines)


def _sunset_overdue_scope(project_id: uuid.UUID, now: datetime) -> tuple[ColumnElement[bool], ...]:
    """Filter clauses for open ``sunset_overdue`` findings joined to their event.

    Shared by the weekly digest and daily sunset alert so both match
    ``tasks.lifecycle``. No branch filter is needed because lifecycle sweeps
    only main-branch events; event clauses hide rows retired since the sweep.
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
    """Build the daily plaintext alert for overdue deprecated events, or ``None``.

    ``Count:`` reports the full ``COUNT(*)`` matching ``_sunset_overdue_scope``
    (matching the weekly digest), while named lines cap at
    ``_SUNSET_ALERT_MAX_EVENTS`` with a truncation tail when exceeded.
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
