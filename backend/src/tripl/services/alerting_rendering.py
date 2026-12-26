from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.alert_templates import (
    ALERT_MESSAGE_FORMAT_PLAIN,
    AlertTemplateContext,
    DriftLineFacts,
    SummaryFacts,
    alert_direction_arrow,
    alert_direction_label,
    alert_scope_label,
    build_drift_line,
    escape_alert_value,
    format_alert_bold,
    format_alert_link,
    format_metric_alert_value,
    format_percent_delta,
    get_default_items_template,
    get_default_message_template,
    get_digest_items_template,
    has_baseline,
    normalize_message_template,
    render_alert_template,
    render_footer_line,
    scope_has_direction,
    summary_sentence,
    trim_alert_text,
)
from tripl.alert_timeline import (
    BucketClock,
    bucket_clock,
    is_recurring,
    recurrence_text,
    reversing_scopes,
    scope_key,
    spans_several_days,
)
from tripl.alerting_matching import SCOPE_METRIC
from tripl.core.alert_schedule import resolve_timezone
from tripl.core.bucketing import to_utc
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.distribution_drift import DistributionDrift, mover_float
from tripl.models.domain_enums import MetricScopeType
from tripl.models.metric_definition import MetricDefinition
from tripl.models.project import Project
from tripl.schemas.alerting import SimulatedRuleFiring

SCOPE_SCHEMA_DRIFT = MetricScopeType.schema.value
SCOPE_RELEASE_REGRESSION = MetricScopeType.release_regression.value

# The parenthetical that rides on ``${expected_count}`` for the one scope whose
# expectation is not a plain baseline. See ``DEFAULT_ALERT_ITEMS_TEMPLATES``.
_ADOPTION_ADJUSTED_LABEL = " (adoption-adjusted)"

# What one alert line is rendered from: a delivered row or a replayed firing.
type AlertLine = AlertDeliveryItem | SimulatedRuleFiring


def drift_facts(line: AlertLine) -> DriftLineFacts:
    """The facts ``${drift_line}``, the summary sentence and the AI note are worded from."""
    return DriftLineFacts(
        scope_type=line.scope_type,
        drift_type=line.drift_type,
        drift_field=line.drift_field,
        sample_value=line.sample_value,
        expected_count=line.expected_count,
        percent_delta=line.percent_delta,
        bucket=line.bucket,
        window_from=line.window_from,
        event_id=line.event_id,
        event_type_id=line.event_type_id,
    )


def _labelled(label: str, text: str) -> str:
    return f"\n  {label}: {text}" if text else ""


def item_template_variables(
    line: AlertLine,
    *,
    message_format: str,
    bucket_label: str,
    span_label: str,
    when: str,
    metric_unit: str | None = None,
    owners: tuple[str, ...] = (),
    peak_label: str = "",
    episodes_label: str = "",
    scope_timeline: str = "",
    recurrence: str = "",
    details_path: str = "",
    monitoring_path: str = "",
    sparkline: str = "",
    top_movers: str = "",
    attribution: str = "",
) -> dict[str, str]:
    """Every per-item template variable, for the send and for the rule preview.

    One function, so a preview promises the message that arrives. The defaulted
    arguments are what a replayed firing cannot know: it was never delivered, so
    it has no links, history, span or owners, and the preview runs no query per
    firing for the trend, movers or attribution. A variable is defined even where
    it is empty, or the renderer would print the literal ``${name}``.

    ``when`` is the bucket as a clause for the sentence; ``scope_timeline`` is
    already-escaped markup.
    """
    facts = drift_facts(line)
    sentence = summary_sentence(
        SummaryFacts(
            drift=facts,
            scope_name=line.scope_name,
            direction=line.direction,
            actual_count=line.actual_count,
            metric_unit=metric_unit,
            when=when,
            owners=owners,
        )
    )
    adoption_adjusted = line.scope_type == SCOPE_RELEASE_REGRESSION and has_baseline(
        line.expected_count
    )
    values: dict[str, object] = {
        "scope_name": line.scope_name,
        "scope_type": line.scope_type,
        "summary_sentence": sentence,
        "scope_label": alert_scope_label(line.scope_type),
        "direction": line.direction,
        "direction_label": alert_direction_label(line.scope_type, line.direction),
        # A percent-unit catalog metric renders its stored fraction x100 with a
        # "%"; percent_delta stays a relative change.
        "actual_count": format_metric_alert_value(line.actual_count, metric_unit),
        "expected_count": format_metric_alert_value(line.expected_count, metric_unit),
        "expected_basis": _ADOPTION_ADJUSTED_LABEL if adoption_adjusted else "",
        "absolute_delta": format_metric_alert_value(line.absolute_delta, metric_unit),
        # A BARE NUMBER by contract, "0.0" at a zero baseline included: operators
        # compose it with their own units (website/docs/use/alerting.md). The
        # default templates use ${percent_delta_label}, which says "no baseline".
        "percent_delta": f"{line.percent_delta:.1f}",
        "percent_delta_label": format_percent_delta(line.percent_delta, line.expected_count),
        "bucket": line.bucket,
        "bucket_label": bucket_label,
        "span_label": span_label,
        "peak_label": peak_label,
        "episodes_label": episodes_label,
        # The separator rides inside, so a first delivery leaves no dangling " · ".
        "recurrence": f" · {recurrence}" if recurrence else "",
        "details_url": details_path,
        "monitoring_url": monitoring_path,
        "details_line": _labelled("details", details_path),
        # An event's catalog entry and its charts are one page, so for an event
        # both paths are equal and only one line is printed.
        "monitoring_line": _labelled(
            "monitoring", monitoring_path if monitoring_path != details_path else ""
        ),
        "drift_field": line.drift_field or "",
        "drift_type": line.drift_type or "",
        "sample_value": line.sample_value or "",
        "drift_line": build_drift_line(facts),
        "sparkline": sparkline,
        "top_movers": top_movers,
        "sparkline_line": _labelled("trend", sparkline),
        "top_movers_line": _labelled("movers", top_movers),
        "attribution": attribution,
        "attribution_line": _labelled("why", attribution),
    }
    return {
        **{name: escape_alert_value(value, message_format) for name, value in values.items()},
        # Finished markup or a bare symbol: escaping these would print the tags.
        "scope_timeline": scope_timeline,
        "direction_arrow": alert_direction_arrow(line.scope_type, line.direction),
        "scope_link": format_alert_link(line.scope_name, details_path, message_format),
    }


def render_firing_item(
    firing: SimulatedRuleFiring,
    *,
    message_format: str,
    items_template: str,
    metric_unit: str | None = None,
    clock: BucketClock | None = None,
) -> str:
    """Render a single simulated firing through the rule's items_template.

    ``clock`` writes the bucket's time as the send would; None writes it in UTC,
    which is also what the send does for an item rendered on its own. The replay
    does not know a bucket's scan interval, so the sentence says "at 14:00" where
    the send says "between 14:00 and 15:00".
    """
    item_clock = clock or BucketClock(zone=resolve_timezone(None), with_date=False)
    bucket_label = item_clock.label(firing.bucket)
    variables = item_template_variables(
        firing,
        message_format=message_format,
        bucket_label=bucket_label,
        span_label=bucket_label,
        when=item_clock.span_label(firing.bucket, None),
        metric_unit=metric_unit,
    )
    return render_alert_template(
        items_template,
        AlertTemplateContext(variables=variables, message_format=message_format),
    ).rstrip()


def render_firings_message(
    rule: AlertRule,
    firings: list[SimulatedRuleFiring],
    *,
    destination: AlertDestination,
    project: Project,
    metric_units: dict[str, str | None] | None = None,
    org_slug: str = "",
) -> tuple[list[str], str]:
    """Render per-firing items + the overall message text for the preview.

    ``metric_units`` maps metric-definition ids (metric-scope ``scope_ref``) to
    display units so percent metrics preview with the same ×100 values the
    live worker sends.
    """
    message_format = rule.message_format or ALERT_MESSAGE_FORMAT_PLAIN
    # Resolved per firing, as the send does: a drift has a default item of its own.
    custom_items_template = normalize_message_template(rule.items_template)
    zone = resolve_timezone(project.timezone)
    clock = BucketClock(
        zone=zone, with_date=spans_several_days((firing.bucket for firing in firings), zone)
    )
    rendered_items = [
        render_firing_item(
            firing,
            message_format=message_format,
            items_template=custom_items_template
            or get_default_items_template(message_format, firing.scope_type),
            metric_unit=(
                (metric_units or {}).get(firing.scope_ref)
                if firing.scope_type == SCOPE_METRIC
                else None
            ),
            clock=clock,
        )
        for firing in firings
    ]
    items_text = "\n".join(item for item in rendered_items if item)

    message_template = normalize_message_template(
        rule.message_template
    ) or get_default_message_template(message_format)
    overall_variables = {
        "project_name": escape_alert_value(project.name, message_format),
        "project_slug": escape_alert_value(project.slug, message_format),
        "org_slug": escape_alert_value(org_slug, message_format),
        "channel": escape_alert_value(destination.type, message_format),
        "destination_name": escape_alert_value(destination.name, message_format),
        "rule_name": escape_alert_value(rule.name, message_format),
        "scan_name": escape_alert_value("(replay)", message_format),
        "matched_count": escape_alert_value(len(firings), message_format),
        "items_count": escape_alert_value(len(firings), message_format),
        "items_text": items_text,
        # The simulator renders whatever the operator typed, so every variable
        # the validator ACCEPTS has to resolve here too — otherwise a template
        # saving cleanly prints "${headline}" back at them in the preview and
        # they cannot tell a typo from an unimplemented variable.
        "headline": escape_alert_value(f"{len(firings)} alerts", message_format),
        "window_label": escape_alert_value("(the digest window)", message_format),
        "ai_explanation_block": "",
        "footer_line": render_footer_line(destination.type, message_format),
    }
    rendered_message = render_alert_template(
        message_template,
        AlertTemplateContext(variables=overall_variables, message_format=message_format),
    ).rstrip()
    return rendered_items, rendered_message


def format_distribution_drift_sample(drift: DistributionDrift) -> str:
    """``psi=0.420; ios 10.0%->30.0%, ...``: a distribution drift's sample text."""
    parts = [f"psi={drift.psi:.3f}"]
    mover_parts: list[str] = []
    for mover in (drift.top_movers or [])[:3]:
        value = str(mover.get("value", ""))
        baseline_share = mover_float(mover.get("baseline_share")) * 100
        current_share = mover_float(mover.get("current_share")) * 100
        mover_parts.append(f"{value} {baseline_share:.1f}%->{current_share:.1f}%")
    if mover_parts:
        parts.append(", ".join(mover_parts))
    return trim_alert_text("; ".join(parts)) or ""


@dataclass(frozen=True, slots=True)
class ItemFacts:
    """What an item's line shows beyond the item's own row."""

    sparkline: str = ""
    top_movers: str = ""
    attribution: str = ""
    owners: tuple[str, ...] = ()
    metric_unit: str | None = None
    bucket_interval: str | None = None


_NO_FACTS = ItemFacts()

_SCOPE_TIMELINE_MAX_INCIDENTS = 4
_SCOPE_TIMELINE_VERBS = {"drop": "dropped", "spike": "spiked"}


def resolve_bucket_intervals(
    session: Session,
    items: list[AlertDeliveryItem],
    scan_interval: str | None,
) -> dict[uuid.UUID, str | None]:
    """The interval each item's bucket was collected at, by item id.

    The scan's, except for a catalog metric that collects on its own: a daily metric
    alerting through an hourly scan has a daily bucket.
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
    if metric_ids:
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


def build_item_template_context(
    item: AlertDeliveryItem,
    *,
    message_format: str,
    facts: ItemFacts = _NO_FACTS,
    clock: BucketClock | None = None,
    scope_timeline: str = "",
) -> AlertTemplateContext:
    """Build per-item template variables for rendering one alert delivery item."""
    item_clock = clock or bucket_clock([item], None)
    episodes = getattr(item, "episodes", None) or 1
    variables = item_template_variables(
        item,
        message_format=message_format,
        bucket_label=item_clock.item_label(item),
        span_label=item_clock.run_label(item, facts.bucket_interval),
        when=item_clock.span_label(item.bucket, facts.bucket_interval),
        metric_unit=facts.metric_unit,
        owners=facts.owners,
        peak_label=item_clock.peak_label(item),
        episodes_label=f" · {episodes} episodes" if episodes > 1 else "",
        scope_timeline=scope_timeline,
        recurrence=recurrence_text(item, item_clock.zone),
        details_path=item.details_path or "",
        monitoring_path=item.monitoring_path or "",
        sparkline=facts.sparkline,
        top_movers=facts.top_movers,
        attribution=facts.attribution,
    )
    return AlertTemplateContext(variables=variables, message_format=message_format)


def _digest_split(
    items: list[AlertDeliveryItem],
) -> tuple[
    list[AlertDeliveryItem],
    list[AlertDeliveryItem],
    list[AlertDeliveryItem],
    list[AlertDeliveryItem],
]:
    """``(drops, spikes, drifts, unbaselined)`` of one digest.

    The headline and the groups must share this split. Ask drift first (its expected
    count of 0 would read as new), and decide new with ``has_baseline``, never a sign
    test: signed metrics have negative baselines.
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


def digest_headline(items: list[AlertDeliveryItem], total: int) -> str:
    """Digest summary line naming counts and worst drop or spike.

    Deterministic: it is the notification preview and must be true with the LLM off.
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
    # A drop before a spike, and a first-time incident before a recurring one.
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


def _by_scope_then_time(
    group: list[AlertDeliveryItem],
    rank: Callable[[AlertDeliveryItem], float],
) -> list[AlertDeliveryItem]:
    """Order ``group`` by each scope's best rank (first-time first), then by time.

    Ties keep the delivery's order, which the drift group (ranked by nothing) relies on.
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


def digest_groups(
    items: list[AlertDeliveryItem],
) -> list[tuple[str, list[AlertDeliveryItem]]]:
    """Order a digest's items into triage groups: drops, spikes, drifts, new.

    Drops first on purpose. Recurring scopes go last inside each group. A scope's
    lines stay together.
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


def _scope_timeline(
    item: AlertDeliveryItem,
    timelines: Mapping[tuple[str, str], list[AlertDeliveryItem]],
    clock: BucketClock,
    message_format: str,
) -> str:
    """Format a reversing scope's timeline suffix, or empty when one-directional.

    The result is finished markup, so the labels and the separators are escaped here.
    """
    incidents = timelines.get(scope_key(item))
    if not incidents:
        return ""
    own = next((index for index, other in enumerate(incidents) if other.id == item.id), 0)
    # The run shown always holds this line's own incident.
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


def _digest_group_note(item: AlertDeliveryItem) -> str:
    """Short heading note explaining drift or unbaselined groups."""
    if not scope_has_direction(item.scope_type):
        return " (the data changed shape, not volume)"
    if not has_baseline(item.expected_count):
        return " (usually a launch, not a breakage)"
    return ""


def build_items_text(
    items: list[AlertDeliveryItem],
    *,
    message_format: str,
    items_template: str | None,
    facts: Mapping[uuid.UUID, ItemFacts] | None = None,
    digest: bool = False,
    clock: BucketClock | None = None,
    timeline_items: list[AlertDeliveryItem] | None = None,
    group_notes: bool = False,
) -> str:
    """Render every item it is given, optionally grouped for a digest.

    Every item: one left out here would still be stamped as notified. Length limits
    are met by sending more messages (``split_telegram_messages``).

    ``timeline_items`` is the whole digest when ``items`` is one message's share of it.
    """
    item_facts = facts or {}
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
            build_item_template_context(
                item,
                message_format=message_format,
                facts=item_facts.get(item.id, _NO_FACTS),
                clock=item_clock,
                scope_timeline=_scope_timeline(item, timelines, item_clock, message_format),
            ),
        ).rstrip()

    if not digest:
        return "\n".join(line for line in (render_one(item) for item in items) if line)

    blocks: list[str] = []
    for heading, group in digest_groups(items):
        rendered = [line for line in (render_one(item) for item in group) if line]
        if not rendered:
            continue
        # Escape the heading first, then bold it: escaping markup prints it literally.
        label = format_alert_bold(escape_alert_value(heading, message_format), message_format)
        note = (
            escape_alert_value(_digest_group_note(group[0]), message_format) if group_notes else ""
        )
        blocks.append("\n".join([label + note, *rendered]))
    return "\n\n".join(blocks)
