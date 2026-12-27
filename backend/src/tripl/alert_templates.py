from __future__ import annotations

import html
import re
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime

from tripl.models.alert_destination import AlertDestinationType
from tripl.models.domain_enums import AlertDriftType, AlertMessageFormat, MetricScopeType

ALERT_MESSAGE_FORMAT_PLAIN = AlertMessageFormat.plain.value
ALERT_MESSAGE_FORMAT_SLACK_MRKDWN = AlertMessageFormat.slack_mrkdwn.value
ALERT_MESSAGE_FORMAT_TELEGRAM_HTML = AlertMessageFormat.telegram_html.value
ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2 = AlertMessageFormat.telegram_markdownv2.value

ALERT_MESSAGE_FORMATS_BY_DESTINATION: dict[str, tuple[str, ...]] = {
    AlertDestinationType.slack: (
        ALERT_MESSAGE_FORMAT_PLAIN,
        ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
    ),
    AlertDestinationType.telegram: (
        ALERT_MESSAGE_FORMAT_PLAIN,
        ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
        ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
    ),
}

# The first line names the PROJECT: the reader is often someone who did not set
# tripl up and meets it first as this message, in a channel other projects post
# to as well. Rule, scan and destination are the setter-up's words, so they
# share one line at the end instead of standing between the reader and the
# items. ``${footer_line}`` says what tripl is and what to do; it is empty on
# ticket, paging and webhook destinations (``render_footer_line``).
DEFAULT_ALERT_MESSAGE_TEMPLATES: dict[str, str] = {
    ALERT_MESSAGE_FORMAT_PLAIN: (
        "[tripl · ${project_name}] ${matched_count} alerts\n\n"
        "${items_text}\n\n"
        "Rule: ${rule_name} · Scan: ${scan_name} · Sent to ${channel}: ${destination_name}"
        "${footer_line}"
    ),
    ALERT_MESSAGE_FORMAT_SLACK_MRKDWN: (
        "*[tripl · ${project_name}] ${matched_count} alerts*\n\n"
        "${items_text}\n\n"
        "Rule: *${rule_name}* · Scan: `${scan_name}` · Sent to ${channel}: ${destination_name}"
        "${footer_line}"
    ),
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML: (
        "<b>[tripl · ${project_name}] ${matched_count} alerts</b>\n\n"
        "${items_text}\n\n"
        "Rule: <b>${rule_name}</b> · Scan: <code>${scan_name}</code> · "
        "Sent to ${channel}: ${destination_name}"
        "${footer_line}"
    ),
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2: (
        "*tripl · ${project_name}: ${matched_count} alerts*\n\n"
        "${items_text}\n\n"
        "Rule: *${rule_name}* · Scan: `${scan_name}` · Sent to ${channel}: ${destination_name}"
        "${footer_line}"
    ),
}

# What tripl is and what to do, for the reader who never chose it. Escaped per
# format by ``render_footer_line``, never pasted raw: MarkdownV2 rejects the
# whole message over one unescaped full stop.
ALERT_FOOTER_TEXT = (
    "tripl checks this project's tracking plan against the events that arrive in the "
    "warehouse and posts here when something breaks. If you know the cause, an editor "
    "marks it on the incident in tripl, under Alerts."
)

# Where a person reads the message as it arrives. A ticket (Jira, Linear), a
# page (PagerDuty) or a webhook body is read by a tool or by someone who chose
# that integration, so the footer would be noise there. ``demo_sink`` stands in
# for a chat channel in the demo, which is where a newcomer first sees one.
FOOTER_DESTINATION_TYPES = frozenset(
    {
        AlertDestinationType.slack.value,
        AlertDestinationType.telegram.value,
        AlertDestinationType.teams.value,
        AlertDestinationType.email.value,
        AlertDestinationType.demo_sink.value,
    }
)

# ``${percent_delta_label}`` includes its unit so it prints "no baseline" when
# expected is 0. ``${expected_basis}`` sits next to ``${expected_count}`` to
# explain adoption-adjusted release regression expectations (empty elsewhere).
# ``${summary_sentence}`` leads immediate defaults only, not digests or custom
# templates.
DEFAULT_ALERT_ITEMS_TEMPLATES: dict[str, str] = {
    **dict.fromkeys(
        (
            ALERT_MESSAGE_FORMAT_PLAIN,
            ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
            ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
        ),
        "- ${summary_sentence}\n"
        "  ${scope_label} ${scope_name}: ${direction_label}, "
        "actual=${actual_count}, expected=${expected_count}${expected_basis}, "
        "delta=${absolute_delta} (${percent_delta_label})"
        "${drift_line}${details_line}${monitoring_line}${attribution_line}"
        "${top_movers_line}${sparkline_line}",
    ),
    # ``=`` is reserved in MarkdownV2 like ``-`` and ``(``: one bare one and
    # Telegram refuses the whole message.
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2: (
        "\\- ${summary_sentence}\n"
        "  ${scope_label} ${scope_name}: ${direction_label}, "
        "actual\\=${actual_count}, expected\\=${expected_count}${expected_basis}, "
        "delta\\=${absolute_delta} \\(${percent_delta_label}\\)"
        "${drift_line}${details_line}${monitoring_line}${attribution_line}"
        "${top_movers_line}${sparkline_line}"
    ),
}

# Default item template for directionless drifts (``DIRECTIONLESS_SCOPES``).
# It omits direction and counts because a drift's counts do not say how far it
# moved. It applies only when the rule uses the default items template.
DEFAULT_DRIFT_ALERT_ITEMS_TEMPLATES: dict[str, str] = {
    **dict.fromkeys(
        (
            ALERT_MESSAGE_FORMAT_PLAIN,
            ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
            ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
        ),
        "- ${summary_sentence}\n"
        "  ${scope_label} ${scope_name}${drift_line}${details_line}${monitoring_line}",
    ),
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2: (
        "\\- ${summary_sentence}\n"
        "  ${scope_label} ${scope_name}${drift_line}${details_line}${monitoring_line}"
    ),
}

ALERT_TEMPLATE_VARIABLES: dict[str, str] = {
    "project_name": "Project display name",
    "project_slug": "Project slug (unique only inside its organization)",
    "org_slug": "Organization slug of the project",
    "channel": "Destination channel",
    "destination_name": "Destination name",
    "rule_name": "Rule name",
    "scan_name": 'Scan name, or "Project-wide" for an alert no scan produced',
    "matched_count": "Number of matched alert items",
    "items_count": "Alias for matched_count",
    "items_text": "Preformatted list of all matched alert items",
    "headline": 'Digest summary line, e.g. "24 alerts - 7 down, 17 up" (digests only)',
    "window_label": (
        'The period a digest covers, in the project timezone, plus a "2/3" marker '
        "on the rare digest that needs more than one message (digests only)"
    ),
    "ai_explanation_block": "The AI note with its trailing blank line, or empty (digests only)",
    "footer_line": (
        "What tripl is and what to do, after a blank line, on chat and email "
        "destinations; empty on ticket, paging and webhook destinations"
    ),
}

ALERT_ITEM_TEMPLATE_VARIABLES: dict[str, str] = {
    "scope_name": "Matched scope name",
    "summary_sentence": (
        "One plain-English sentence for the item, naming its owners when it has any, e.g. "
        '"checkout_open arrived 40% less often than usual between 14:00 and 15:00 (owner: Ann)."'
    ),
    "scope_type": "Matched scope type",
    "scope_label": "Matched scope label",
    "direction": "Direction: spike or drop",
    "direction_label": "Direction: up or down; drift for the drift kinds, which have none",
    "actual_count": "Actual count",
    "expected_count": "Expected count",
    "expected_basis": (
        "How the expected count was derived, when it is not a plain baseline "
        '("(adoption-adjusted)" for release regressions; empty otherwise)'
    ),
    "absolute_delta": "Absolute delta",
    "percent_delta": (
        "Percent delta as a bare number. Prints 0 when there was no baseline, so "
        "prefer percent_delta_label unless you need the raw number"
    ),
    "percent_delta_label": 'Percent delta with its "%" sign, or "no baseline" when expected is 0',
    "bucket": "Anomaly bucket timestamp",
    "bucket_label": (
        'The bucket as a short time in the project timezone: "03:00", "Nov 26 03:00" when '
        'the digest window covers more than one day, "Nov 26" for a daily bucket. On a '
        "digest line covering several buckets it is the peak bucket, the one the numbers "
        "come from"
    ),
    "span_label": (
        "When the incident ran: in a digest, the latest unbroken run of anomalous buckets "
        'with its length, e.g. "14:00–16:00 (3h)"; for a single bucket, and outside a '
        "digest, the same text as bucket_label"
    ),
    "peak_label": (
        "In a digest line covering more than one bucket: a leading separator and the bucket "
        'the numbers come from, e.g. ", peak 15:00"; empty otherwise. On such a line the '
        "counts, the percent and bucket_label all describe that peak bucket"
    ),
    "episodes_label": (
        "When the scope fired in separate runs inside one digest window: a leading separator "
        'and how many, e.g. " · 2 episodes"; empty otherwise. span_label is the latest run'
    ),
    "scope_timeline": (
        "In a digest, when the scope both dropped and spiked in the window: its incidents "
        'in time order with a leading space, e.g. " ↕ dropped at 03:00, spiked at 14:00", '
        "each linked on formats that support links; empty otherwise"
    ),
    "recurrence": (
        "When this incident was delivered before: a leading separator and how often since when, "
        'e.g. " · recurring: 34 deliveries since Aug 8"; empty for a first delivery'
    ),
    "details_url": "Event details URL",
    "monitoring_url": "Monitoring URL",
    "details_line": "Rendered details line with leading newline when URL exists",
    "monitoring_line": "Rendered monitoring line with leading newline when URL exists",
    "drift_field": (
        "Drift field name; the property name for value and property drift "
        "(empty for metric anomalies)"
    ),
    "drift_type": (
        "Drift type (empty for metric anomalies); for property drift one of new_property, "
        "missing_required, type_change"
    ),
    "sample_value": "Drift sample value (empty when unavailable)",
    "drift_line": "Rendered drift line with leading newline when drift context exists",
    "sparkline": "ASCII sparkline of recent bucket counts (empty if no history)",
    "top_movers": "Inline summary of top-3 breakdown movers (empty if none)",
    "sparkline_line": "Rendered trend line with leading newline when sparkline exists",
    "top_movers_line": "Rendered movers line with leading newline when movers exist",
    "attribution": (
        "Why it moved, as stored at detection time: the breakdown value that explains "
        'the delta, e.g. "92% of the drop comes from platform = ios (−3,120 of −3,390)", '
        "plus a release that crossed the activation gate in the window (empty if none)"
    ),
    "attribution_line": "Rendered attribution line with leading newline when one exists",
    "direction_arrow": "A single up/down arrow for the direction; a diamond for the drift kinds",
    "scope_link": (
        "Scope name linked to its incident on formats that support links; the bare name on plain"
    ),
}

# Digest templates are used only for scheduled digests when the rule has no
# custom template. Custom templates always win, and immediate deliveries never
# use these templates.
DIGEST_ALERT_MESSAGE_TEMPLATES: dict[str, str] = {
    ALERT_MESSAGE_FORMAT_PLAIN: (
        "[tripl · ${project_name}] ${headline}\n${window_label}\n"
        "${ai_explanation_block}${items_text}${footer_line}"
    ),
    ALERT_MESSAGE_FORMAT_SLACK_MRKDWN: (
        "*[tripl · ${project_name}] ${headline}*\n${window_label}\n"
        "${ai_explanation_block}${items_text}${footer_line}"
    ),
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML: (
        "<b>[tripl · ${project_name}] ${headline}</b>\n${window_label}\n"
        "${ai_explanation_block}${items_text}${footer_line}"
    ),
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2: (
        "*tripl · ${project_name}: ${headline}*\n${window_label}\n"
        "${ai_explanation_block}${items_text}${footer_line}"
    ),
}

# Keep each digest item on one line: ``${top_movers_line}``, ``${attribution_line}``
# and ``${sparkline_line}`` start with a newline, so leave them out. Only plain
# adds ``${details_line}``, because it cannot hide a link behind a label.
# ``${direction_arrow}`` leads because the group heading scrolls out of view.
# ``${span_label}`` is the latest run, but the counts belong to ``${peak_label}``.
# Escape literal parentheses in MarkdownV2 or Telegram rejects the whole message.
DIGEST_ALERT_ITEMS_TEMPLATES: dict[str, str] = {
    ALERT_MESSAGE_FORMAT_PLAIN: (
        "${direction_arrow} ${span_label} ${scope_name} ${actual_count} vs ${expected_count} "
        "(${percent_delta_label})${peak_label}${episodes_label}${scope_timeline}${recurrence}"
        "${details_line}"
    ),
    **dict.fromkeys(
        (ALERT_MESSAGE_FORMAT_SLACK_MRKDWN, ALERT_MESSAGE_FORMAT_TELEGRAM_HTML),
        "${direction_arrow} ${span_label} ${scope_link} ${actual_count} vs ${expected_count} "
        "(${percent_delta_label})${peak_label}${episodes_label}${scope_timeline}${recurrence}",
    ),
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2: (
        "${direction_arrow} ${span_label} ${scope_link} ${actual_count} vs ${expected_count} "
        "\\(${percent_delta_label}\\)${peak_label}${episodes_label}${scope_timeline}"
        "${recurrence}"
    ),
}

# A drift in a digest: its kind and scope, under the drift group's heading
# (``services.alerting.alerting_rendering.digest_groups``). It omits "actual vs
# expected" because a drift's counts do not say how far it moved. The linked page
# shows what changed. ``${bucket_label}`` uses the same clock as every digest line.
DIGEST_DRIFT_ALERT_ITEMS_TEMPLATES: dict[str, str] = {
    ALERT_MESSAGE_FORMAT_PLAIN: (
        "${direction_arrow} ${bucket_label} ${scope_label} ${scope_name}${recurrence}"
        "${details_line}"
    ),
    **dict.fromkeys(
        (
            ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
            ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
            ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
        ),
        "${direction_arrow} ${bucket_label} ${scope_label} ${scope_link}${recurrence}",
    ),
}

# Formats whose syntax can hide a URL behind a label. ``plain`` cannot, which is
# why its digest template above keeps ``${details_line}`` — dropping the link
# there would lose the way to reach the incident entirely.
LINK_CAPABLE_ALERT_FORMATS = frozenset(
    {
        ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
        ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
        ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
    }
)


def escape_alert_link_url(url: str, message_format: str) -> str:
    """Escape a URL for a link target slot, not a label slot.

    ``escape_alert_value`` would put literal backslashes into a MarkdownV2 URL
    and break the link, so MarkdownV2 percent-encodes only ``\\`` and ``)``. Slack
    and HTML use entity escaping, and Slack also percent-encodes ``|``.
    """
    if message_format == ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2:
        # Only the two characters that would close the link early.
        return url.replace("\\", "%5C").replace(")", "%29")
    if message_format == ALERT_MESSAGE_FORMAT_SLACK_MRKDWN:
        # ``|`` separates the url from the label inside ``<url|label>``, so a
        # bare one in the url would cut it short and turn the rest into label.
        return escape_alert_value(url, message_format).replace("|", "%7C")
    if message_format == ALERT_MESSAGE_FORMAT_TELEGRAM_HTML:
        return escape_alert_value(url, message_format)
    return url


def format_alert_link(label: str, url: str, message_format: str) -> str:
    """A label linked to a URL, or the bare escaped label when the format cannot."""
    safe_label = escape_alert_value(label, message_format)
    if not url or message_format not in LINK_CAPABLE_ALERT_FORMATS:
        return safe_label
    safe_url = escape_alert_link_url(url, message_format)
    if message_format == ALERT_MESSAGE_FORMAT_TELEGRAM_HTML:
        return f'<a href="{safe_url}">{safe_label}</a>'
    if message_format == ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2:
        return f"[{safe_label}]({safe_url})"
    return f"<{safe_url}|{safe_label}>"


def format_alert_bold(text: str, message_format: str) -> str:
    """Wrap an already-escaped string in bold markup for ``message_format``.

    The caller must escape ``text`` first: escaping after wrapping turns the
    bold markers into literal characters, and leaving underscores unescaped
    breaks MarkdownV2 parsing.
    """
    if message_format == ALERT_MESSAGE_FORMAT_TELEGRAM_HTML:
        return f"<b>{text}</b>"
    if message_format in (
        ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
        ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
    ):
        return f"*{text}*"
    return text


def render_footer_line(destination_type: str | None, message_format: str) -> str:
    """``${footer_line}``: the escaped footer after a blank line, or empty.

    Empty for every destination outside ``FOOTER_DESTINATION_TYPES``, so a
    default template renders on a ticket or a webhook exactly as it reads
    without the footer.
    """
    if destination_type not in FOOTER_DESTINATION_TYPES:
        return ""
    return footer_suffix(message_format)


def footer_suffix(message_format: str) -> str:
    """The footer as a default message ends with it in ``message_format``.

    What the senders look for when something must go ABOVE the footer (an AI
    note) or the footer must be said once (a split or combined message).
    """
    return "\n\n" + escape_alert_value(ALERT_FOOTER_TEXT, message_format)


def get_digest_message_template(message_format: str | None) -> str:
    fmt = message_format or ALERT_MESSAGE_FORMAT_PLAIN
    return DIGEST_ALERT_MESSAGE_TEMPLATES.get(
        fmt, DIGEST_ALERT_MESSAGE_TEMPLATES[ALERT_MESSAGE_FORMAT_PLAIN]
    )


def get_digest_items_template(message_format: str | None, scope_type: str | None = None) -> str:
    """A digest's default item for the format: a drift's own for a drift ``scope_type``."""
    fmt = message_format or ALERT_MESSAGE_FORMAT_PLAIN
    templates = (
        DIGEST_ALERT_ITEMS_TEMPLATES
        if scope_type is None or scope_has_direction(scope_type)
        else DIGEST_DRIFT_ALERT_ITEMS_TEMPLATES
    )
    return templates.get(fmt, templates[ALERT_MESSAGE_FORMAT_PLAIN])


_ALERT_TEMPLATE_VAR_RE = re.compile(r"\$\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
_TELEGRAM_MARKDOWNV2_SPECIAL_CHARS = set("_*[]()~`>#+-=|{}.!\\")

# Catalog metric unit that marks stored-fraction values (0.08 == 8%).
METRIC_UNIT_PERCENT = "%"

# What the percent parenthetical says when there is nothing to divide by.
NO_BASELINE_LABEL = "no baseline"

# Label used in rendered alert text for a delivery no scan produced.
PROJECT_WIDE_SCAN_LABEL = "Project-wide"

# The ``local_notice`` a ``demo_sink`` delivery carries in its payload snapshot.
# One constant for both writers — the demo seeder that records the initial
# delivery and the worker's demo_sink dispatch branch (send, retry, simulate) —
# so a freshly seeded delivery and a retried one always describe themselves the
# same way.
DEMO_SINK_LOCAL_NOTICE = (
    "Simulated local delivery (demo_sink) — rendered and recorded locally with "
    "no external message sent."
)


@dataclass(frozen=True)
class AlertTemplateContext:
    variables: dict[str, str]
    message_format: str


def normalize_message_template(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def normalize_message_format(value: str | None) -> str:
    return value or ALERT_MESSAGE_FORMAT_PLAIN


def get_default_message_template(message_format: str | None) -> str:
    normalized_format = normalize_message_format(message_format)
    return DEFAULT_ALERT_MESSAGE_TEMPLATES.get(
        normalized_format,
        DEFAULT_ALERT_MESSAGE_TEMPLATES[ALERT_MESSAGE_FORMAT_PLAIN],
    )


def get_default_items_template(message_format: str | None, scope_type: str | None = None) -> str:
    """The default item for the format: a drift's own for a drift ``scope_type``."""
    normalized_format = normalize_message_format(message_format)
    templates = (
        DEFAULT_ALERT_ITEMS_TEMPLATES
        if scope_type is None or scope_has_direction(scope_type)
        else DEFAULT_DRIFT_ALERT_ITEMS_TEMPLATES
    )
    return templates.get(normalized_format, templates[ALERT_MESSAGE_FORMAT_PLAIN])


def get_supported_message_formats(destination_type: str) -> tuple[str, ...]:
    return ALERT_MESSAGE_FORMATS_BY_DESTINATION.get(destination_type, (ALERT_MESSAGE_FORMAT_PLAIN,))


def _reject_unknown_placeholders(
    template: str | None, allowed: Collection[str], template_name: str
) -> None:
    unknown = sorted(set(_ALERT_TEMPLATE_VAR_RE.findall(template or "")) - set(allowed))
    if unknown:
        raise ValueError(
            f"Unknown placeholders in the {template_name} template: "
            + ", ".join("${" + name + "}" for name in unknown)
        )


def validate_template_configuration(
    *,
    destination_type: str,
    message_format: str | None,
    message_template: str | None,
    items_template: str | None,
) -> tuple[str, str | None, str | None]:
    normalized_format = normalize_message_format(message_format)
    supported_formats = get_supported_message_formats(destination_type)
    if normalized_format not in supported_formats:
        raise ValueError(
            f"Message format {normalized_format!r} is not supported for {destination_type}"
        )

    normalized_template = normalize_message_template(message_template)
    _reject_unknown_placeholders(normalized_template, ALERT_TEMPLATE_VARIABLES, "message")
    normalized_items_template = normalize_message_template(items_template)
    _reject_unknown_placeholders(normalized_items_template, ALERT_ITEM_TEMPLATE_VARIABLES, "item")

    return normalized_format, normalized_template, normalized_items_template


def escape_alert_value(value: object, message_format: str) -> str:
    text = _stringify_alert_value(value)
    if message_format == ALERT_MESSAGE_FORMAT_TELEGRAM_HTML:
        return html.escape(text, quote=True)
    if message_format == ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2:
        return "".join(
            f"\\{char}" if char in _TELEGRAM_MARKDOWNV2_SPECIAL_CHARS else char for char in text
        )
    if message_format == ALERT_MESSAGE_FORMAT_SLACK_MRKDWN:
        return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return text


def escape_slack_plain_text(text: str) -> str:
    """Escape a finished plain-format message for Slack at send time.

    Slack parses ``&``, ``<``, and ``>`` as mentions and links even with
    ``mrkdwn: false``. Plain format skips per-value escaping, so call this once
    for plain Slack messages only, never for mrkdwn messages.
    """
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def render_alert_template(template: str, context: AlertTemplateContext) -> str:
    return _ALERT_TEMPLATE_VAR_RE.sub(
        lambda match: context.variables.get(match.group(1), match.group(0)),
        template,
    )


def _stringify_alert_value(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, float):
        return f"{value:.1f}" if not value.is_integer() else str(int(value))
    return str(value)


def format_metric_alert_value(value: float, unit: str | None) -> str | float:
    """Format a metric-scope value, scaling ``%`` unit fractions by 100.

    Metrics with unit ``%`` store fractions (0.08 formats as "8%", 0.083 as
    "8.3%"); rounding to 10 decimals drops binary float noise. Other units pass
    through unchanged.
    """
    if unit != METRIC_UNIT_PERCENT:
        return value
    scaled = round(float(value) * 100, 10)
    return f"{_stringify_alert_value(scaled)}%"


def has_baseline(expected_count: float) -> bool:
    """Return whether ``expected_count`` is a real baseline to divide by.

    Only zero means none, and the stored ``percent_delta`` is then a 0.0 placeholder.
    A negative catalog metric expectation is a real baseline, so never test ``> 0``.
    Call this instead of repeating the test. ``rule_matches_anomaly`` has its own
    ``!= 0`` check, which must stay the same.
    """
    return expected_count != 0


def percent_delta_of(actual_count: float, expected_count: float) -> float:
    """Single definition of stored ``percent_delta`` across delivery, snapshot, and simulation.

    Uses ``abs`` on numerator and divisor so signed baselines keep positive
    magnitude. Returns 0.0 when ``not has_baseline(expected_count)``; outbound
    encoders must format via :func:`format_percent_delta` or :func:`percent_delta_or_none`.
    """
    if not has_baseline(expected_count):
        return 0.0
    return abs(actual_count - expected_count) / abs(expected_count) * 100


def format_percent_delta(percent_delta: float, expected_count: float, *, spec: str = ".1f") -> str:
    """Format ``percent_delta`` with ``%``, or ``NO_BASELINE_LABEL`` when there is no baseline.

    Gates on :func:`has_baseline` to match :func:`percent_delta_of`. ``spec``
    controls float formatting (for example ``".1f"`` in templates or ``"+.0f"``
    in AI prompts).
    """
    if has_baseline(expected_count):
        return f"{percent_delta:{spec}}%"
    return NO_BASELINE_LABEL


def percent_delta_or_none(percent_delta: float, expected_count: float) -> float | None:
    """Return ``percent_delta`` when ``has_baseline(expected_count)``, else ``None``.

    JSON twin of :func:`format_percent_delta`. Hides the stored 0.0 NOT NULL
    placeholder so API and webhook consumers do not mistake a no-baseline event
    for a zero-percent change.
    """
    if has_baseline(expected_count):
        return percent_delta
    return None


# Shared wording for ``${scope_label}`` and ``${drift_line}`` across delivered
# items and simulator previews (via ``alerting_rendering.drift_facts``), quoted
# in ``website/docs/use/alerting.md``. Scope values come from ``MetricScopeType``
# instead of ``tripl.alerting_matching`` so this module stays a leaf below it.

_SCOPE_RELEASE_REGRESSION = MetricScopeType.release_regression.value
_SCOPE_VARIABLE_VALUE_DRIFT = MetricScopeType.variable_value_drift.value
_SCOPE_SOURCE_FRESHNESS = MetricScopeType.source_freshness.value
_SCOPE_LIFECYCLE = MetricScopeType.lifecycle.value
_SCOPE_PROPERTY_DRIFT = MetricScopeType.property_drift.value

ALERT_SCOPE_LABELS: dict[str, str] = {
    MetricScopeType.project_total.value: "Project total",
    MetricScopeType.event_type.value: "Event type",
    MetricScopeType.event.value: "Event",
    MetricScopeType.metric.value: "Metric",
    MetricScopeType.schema.value: "Schema drift",
    MetricScopeType.distribution.value: "Distribution drift",
    _SCOPE_VARIABLE_VALUE_DRIFT: "Property value drift",
    _SCOPE_RELEASE_REGRESSION: "Release regression",
    _SCOPE_SOURCE_FRESHNESS: "Source freshness",
    _SCOPE_LIFECYCLE: "Event lifecycle",
    _SCOPE_PROPERTY_DRIFT: "Property drift",
}


def alert_scope_label(scope_type: str) -> str:
    """The human name a rendered item gives a scope, for ``${scope_label}``.

    Shared by delivered messages and simulator previews so their scope labels
    stay identical. Unknown future scopes still fall back to their raw value.
    """
    return ALERT_SCOPE_LABELS.get(scope_type, str(scope_type))


# The drift kinds: a change of shape, with no rise or fall to report. Their
# stored ``direction="spike"`` is a placeholder. ``rule_matches_anomaly`` skips
# the Spikes and Drops toggles for them, but a ``direction`` filter still reads
# it. Their counts do not measure how far something moved. The frontend's
# ``scopeHasDirection`` (``lib/alertStatus.ts``) must name the same four.
DIRECTIONLESS_SCOPES = frozenset(
    {
        MetricScopeType.schema.value,
        MetricScopeType.distribution.value,
        _SCOPE_VARIABLE_VALUE_DRIFT,
        _SCOPE_PROPERTY_DRIFT,
    }
)


def scope_has_direction(scope_type: str) -> bool:
    """Whether an item of this scope has a direction, and counts that say how far it moved."""
    return scope_type not in DIRECTIONLESS_SCOPES


def alert_direction_label(scope_type: str, direction: str) -> str:
    """``${direction_label}``: "up" or "down", or "drift" for a drift kind."""
    if not scope_has_direction(scope_type):
        return "drift"
    return "up" if direction == "spike" else "down"


def alert_direction_arrow(scope_type: str, direction: str) -> str:
    """``${direction_arrow}``: ▲ or ▼, or ◆ for a drift kind; one UTF-16 unit each."""
    if not scope_has_direction(scope_type):
        return "◆"
    return "▲" if direction == "spike" else "▼"


@dataclass(frozen=True)
class DriftLineFacts:
    """Inputs for ``${drift_line}``, built by ``alerting_rendering.drift_facts``.

    ``window_from`` is set only for release regressions (the rollout-overlap
    window start); other scopes leave it ``None``.
    """

    scope_type: str
    drift_type: str | None = None
    drift_field: str | None = None
    sample_value: str | None = None
    expected_count: float = 0.0
    percent_delta: float = 0.0
    bucket: datetime | None = None
    window_from: datetime | None = None
    event_id: uuid.UUID | None = None
    event_type_id: uuid.UUID | None = None


_RELEASE_KIND_LABELS = {"missing": "disappeared", "volume_drop": "dropped"}

# Headline per freshness ``drift_type``. ``source_late``: the scan runs but the
# newest event it sees is old — the warehouse load is delayed.
# ``source_overdue``: the scan itself has not completed a collection in time.
_FRESHNESS_STATUS_LABELS = {
    AlertDriftType.source_late.value: "Data late",
    AlertDriftType.source_overdue.value: "Scan overdue",
}


def plain_alert_number(value: float) -> str:
    """Stringify a number exactly as ``${expected_count}`` does, unescaped.

    The basis clause is escaped as a whole by its caller, so escaping here too
    would double-escape it under MarkdownV2. The plain format is the shared
    stringifier's pass-through branch, which is all this needs.
    """
    return escape_alert_value(value, ALERT_MESSAGE_FORMAT_PLAIN)


def _release_scope_noun(facts: DriftLineFacts) -> str:
    """What the regressed scope IS, so the basis sentence can name it."""
    if facts.event_id is not None:
        return "event"
    if facts.event_type_id is not None:
        return "event type"
    return "scope"


def _format_window_span(facts: DriftLineFacts) -> str | None:
    """Return the window span like ``"51h"`` between ``window_from`` and ``bucket``.

    Only release regressions carry ``window_from``. Returns ``None`` when either
    timestamp is absent or the rounded span is under 1 hour so ``"0h"`` is never
    emitted.
    """
    if facts.window_from is None or facts.bucket is None:
        return None
    hours = round((facts.bucket - facts.window_from).total_seconds() / 3600)
    if hours < 1:
        return None
    return f"{hours}h"


def release_regression_basis(facts: DriftLineFacts) -> str:
    """Build the release-regression explanation line for alerts and AI prompts.

    Explains that ``expected_count`` scales the previous release's share to the
    new release's volume so low adoption does not look like a false drop. Public
    because ``alerts_messages._build_ai_explanation`` quotes this exact clause.
    """
    kind_label = _RELEASE_KIND_LABELS.get(facts.drift_type or "", "regressed")
    version = facts.drift_field or "the new release"
    previous = facts.sample_value or "the previous release"
    span = _format_window_span(facts)
    window_clause = f" over the {span} rollout overlap" if span else ""
    line = f"{kind_label} in {version} vs {previous}{window_clause}"
    if not has_baseline(facts.expected_count):
        # No baseline: there is no ratio to explain and ${percent_delta_label}
        # already says "no baseline". Adding the formula here would quote a
        # zero as if it were an expectation. Through ``has_baseline`` so that it
        # is the SAME question ``format_percent_delta`` answers four lines down:
        # a signed expectation renders a real percentage there, and this sentence
        # has to explain the ratio rather than deny there is one.
        return line
    return (
        f"{line}; {plain_alert_number(facts.expected_count)} is {previous}'s share "
        f"of this {_release_scope_noun(facts)} at {version}'s own volume, so "
        f"{format_percent_delta(facts.percent_delta, facts.expected_count)} "
        f"is share-for-share"
    )


def source_freshness_line(facts: DriftLineFacts) -> str:
    """Build the source-freshness clause from the shared drift columns.

    ``signals._get_source_freshness_candidates`` populates ``drift_type`` with
    the status, ``drift_field`` with the scan name, and ``sample_value`` with
    the lag description.
    """
    headline = _FRESHNESS_STATUS_LABELS.get(facts.drift_type or "", "Data late")
    scan = facts.drift_field or "scan"
    if facts.sample_value:
        return f"{headline}: {scan} \u2014 {facts.sample_value}"
    return f"{headline}: {scan}"


# Lifecycle finding headlines keyed by ``drift_type`` (``AlertDriftType`` /
# ``LifecycleFindingKind`` values).
LIFECYCLE_KIND_SUNSET_OVERDUE = AlertDriftType.sunset_overdue.value
LIFECYCLE_KIND_SUCCESSOR_SILENT = AlertDriftType.successor_silent.value
_LIFECYCLE_KIND_LABELS = {
    LIFECYCLE_KIND_SUNSET_OVERDUE: "Sunset overdue",
    LIFECYCLE_KIND_SUCCESSOR_SILENT: "Successor silent",
}


def lifecycle_line(facts: DriftLineFacts) -> str:
    """Build the lifecycle clause from the shared drift columns.

    ``load_lifecycle_candidates`` puts the kind in ``drift_type`` and the detail clause
    in ``sample_value``. ``drift_field`` is the event the message names: the successor
    for ``successor_silent`` when its name is known, not the event in ``event_id``.
    """
    headline = _LIFECYCLE_KIND_LABELS.get(facts.drift_type or "", "Event lifecycle")
    if facts.sample_value:
        return f"{headline}: {facts.sample_value}"
    if facts.drift_field:
        return f"{headline}: {facts.drift_field}"
    return headline


# Property drift headlines keyed by ``drift_type`` (``PropertyDriftKind``
# values), ordered most severe first.
_PROPERTY_DRIFT_KIND_LABELS = {
    AlertDriftType.missing_required.value: "Missing required property",
    AlertDriftType.type_change.value: "Property type changed",
    AlertDriftType.new_property.value: "New property",
}


def property_drift_line(facts: DriftLineFacts) -> str:
    """Build the property-drift clause from the shared drift columns.

    ``alerting_property_drift`` populates ``drift_type`` with the kind,
    ``drift_field`` with the property name, and ``sample_value`` with the
    observed detail.
    """
    headline = _PROPERTY_DRIFT_KIND_LABELS.get(facts.drift_type or "", "Property drift")
    subject = f"{headline} ${{{facts.drift_field}}}" if facts.drift_field else headline
    return f"{subject}: {facts.sample_value}" if facts.sample_value else subject


def drift_statement(facts: DriftLineFacts) -> str:
    """Format the three drift columns for one item without a prefix, or ``""``.

    Shared by ``${drift_line}`` and the AI prompt so every drift kind is worded
    in one place.
    """
    if facts.scope_type == _SCOPE_RELEASE_REGRESSION:
        return release_regression_basis(facts)
    if facts.scope_type == _SCOPE_SOURCE_FRESHNESS:
        return source_freshness_line(facts)
    if facts.scope_type == _SCOPE_LIFECYCLE:
        return lifecycle_line(facts)
    if facts.scope_type == _SCOPE_PROPERTY_DRIFT:
        return property_drift_line(facts)
    if facts.scope_type == _SCOPE_VARIABLE_VALUE_DRIFT:
        observed_clause = f" observed {facts.sample_value}" if facts.sample_value else ""
        return f"${{{facts.drift_field}}}{observed_clause}"
    drift_parts = [
        facts.drift_type or "",
        facts.drift_field or "",
        f"sample={facts.sample_value}" if facts.sample_value else "",
    ]
    return " ".join(part for part in drift_parts if part)


# What ``${drift_line}`` puts before the statement; the scopes whose statement
# opens with its own headline have none.
_DRIFT_LINE_PREFIXES = {
    _SCOPE_RELEASE_REGRESSION: "release: ",
    _SCOPE_SOURCE_FRESHNESS: "",
    _SCOPE_LIFECYCLE: "",
    _SCOPE_PROPERTY_DRIFT: "",
    _SCOPE_VARIABLE_VALUE_DRIFT: "value drift: ",
}


def build_drift_line(facts: DriftLineFacts) -> str:
    """Build ``${drift_line}`` with its leading ``"\\n  "``, or ``""`` when empty.

    Count anomalies produce ``""`` so default item templates emit no blank line.
    The caller escapes the returned text once for its message format.
    """
    statement = drift_statement(facts)
    prefix = _DRIFT_LINE_PREFIXES.get(facts.scope_type, "drift: ")
    return f"\n  {prefix}{statement}" if statement else ""


# Plain-English ``${summary_sentence}`` builder for immediate default items.
# Lives in this leaf module so simulator previews and delivered messages match.

_SCOPE_PROJECT_TOTAL = MetricScopeType.project_total.value
_SCOPE_EVENT_TYPE = MetricScopeType.event_type.value
_SCOPE_METRIC = MetricScopeType.metric.value
_SCOPE_DISTRIBUTION = MetricScopeType.distribution.value
_SPIKE = "spike"

_NO_BASELINE_YET = "with no baseline yet to compare against"

# How many owners the sentence names before it counts the rest.
_SUMMARY_MAX_OWNERS = 2


@dataclass(frozen=True)
class SummaryFacts:
    """What ``${summary_sentence}`` says, beyond the drift facts.

    ``when`` is the bucket as a clause ("between 14:00 and 15:00", "on Nov 26",
    "at 14:00"; see ``alert_timeline.BucketClock.span_label``), empty when there
    is no bucket worth naming. ``owners`` are display names, in order.
    """

    drift: DriftLineFacts
    scope_name: str
    direction: str
    actual_count: float
    metric_unit: str | None = None
    when: str = ""
    owners: tuple[str, ...] = ()


def _trim_number(value: float, *, decimals: int = 1) -> str:
    text = f"{value:.{decimals}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _percent_words(percent_delta: float) -> str:
    """``40%``, ``7.5%``: whole above ten, one decimal below it.

    Never ``100%`` short of 100: "arrived 100% less often" says nothing came.
    """
    value = abs(percent_delta)
    text = _trim_number(value, decimals=0 if value >= 10 else 1)
    return "99%" if text == "100" and value < 100 else f"{text}%"


def _times_words(actual_count: float, expected_count: float) -> str:
    """``twice``, ``3.5 times``: how a rise past doubling reads more plainly than ``250%``."""
    ratio = _trim_number(abs(actual_count) / abs(expected_count))
    return "twice" if ratio == "2" else f"{ratio} times"


def _owners_clause(owners: tuple[str, ...]) -> str:
    named = [owner for owner in owners if owner]
    if not named:
        return ""
    if len(named) == 1:
        return f" (owner: {named[0]})"
    shown = named[:_SUMMARY_MAX_OWNERS]
    rest = len(named) - len(shown)
    listed = f"{', '.join(shown)} and {rest} more" if rest else " and ".join(shown)
    return f" (owners: {listed})"


def _with_when(text: str, when: str) -> str:
    return f"{text} {when}" if when else text


def _volume_subject(facts: SummaryFacts) -> str:
    if facts.drift.scope_type == _SCOPE_PROJECT_TOTAL:
        return "All events"
    if facts.drift.scope_type == _SCOPE_EVENT_TYPE:
        return f"Events of type {facts.scope_name}"
    return facts.scope_name


def _volume_sentence(facts: SummaryFacts) -> str:
    subject = _volume_subject(facts)
    expected = facts.drift.expected_count
    percent = _percent_words(facts.drift.percent_delta)
    if not has_baseline(expected):
        count = plain_alert_number(facts.actual_count)
        times = "once" if facts.actual_count == 1 else f"{count} times"
        return f"{_with_when(f'{subject} arrived {times}', facts.when)}, {_NO_BASELINE_YET}"
    if facts.direction != _SPIKE:
        if facts.actual_count == 0:
            missing = _with_when(f"{subject} did not arrive at all", facts.when)
            return f"{missing}, against a usual {plain_alert_number(expected)}"
        return _with_when(f"{subject} arrived {percent} less often than usual", facts.when)
    if facts.drift.percent_delta >= 100:
        times = _times_words(facts.actual_count, expected)
        return _with_when(f"{subject} arrived {times} as often as usual", facts.when)
    return _with_when(f"{subject} arrived {percent} more often than usual", facts.when)


def _metric_sentence(facts: SummaryFacts) -> str:
    name = facts.scope_name
    expected = facts.drift.expected_count
    actual_text = _stringify_alert_value(
        format_metric_alert_value(facts.actual_count, facts.metric_unit)
    )
    expected_text = _stringify_alert_value(format_metric_alert_value(expected, facts.metric_unit))
    if not has_baseline(expected):
        return f"{_with_when(f'{name} was {actual_text}', facts.when)}, {_NO_BASELINE_YET}"
    side = "higher" if facts.direction == _SPIKE else "lower"
    if facts.metric_unit == METRIC_UNIT_PERCENT:
        # A relative change of a percentage ("31% lower than 6.1%") is the
        # misreading waiting to happen; the distance in points is not.
        points = _trim_number(abs(facts.actual_count - expected) * 100)
        unit = "point" if points == "1" else "points"
        was = _with_when(f"{name} was {actual_text} against a usual {expected_text}", facts.when)
        return f"{was}, {points} {unit} {side}"
    if side == "higher" and facts.drift.percent_delta >= 100:
        change = f"{_times_words(facts.actual_count, expected)} its usual value"
    else:
        change = f"{_percent_words(facts.drift.percent_delta)} {side} than usual"
    was = _with_when(f"{name} was {change}", facts.when)
    return f"{was} ({actual_text} against {expected_text})"


def _release_sentence(facts: SummaryFacts) -> str:
    drift = facts.drift
    version = drift.drift_field or "the new release"
    previous = drift.sample_value or "the previous release"
    if drift.drift_type == "missing":
        return f"{facts.scope_name} stopped arriving in {version}; {previous} still sends it"
    if not has_baseline(drift.expected_count):
        return f"{facts.scope_name} dropped in {version} compared with {previous}"
    # The release line under the sentence says how the share was adjusted
    # for adoption; the sentence only names the fall and the two versions.
    return (
        f"{facts.scope_name} arrived {_percent_words(drift.percent_delta)} less often in "
        f"{version} than in {previous}"
    )


_PROPERTY_DRIFT_SENTENCES = {
    AlertDriftType.missing_required.value: (
        "{name} is missing a property the tracking plan requires"
    ),
    AlertDriftType.type_change.value: "A property of {name} changed type",
    AlertDriftType.new_property.value: "{name} carries a property the tracking plan does not list",
}


# A schema drift's scope name already carries its column ("checkout.amount").
_SCHEMA_DRIFT_SENTENCES = {
    "new_field": "{name} is a new column in the warehouse",
    "missing_field": "{name} is no longer in the warehouse",
    "type_changed": "{name} changed type in the warehouse",
}


def _drift_sentence(facts: SummaryFacts) -> str:
    drift = facts.drift
    name = facts.scope_name
    if drift.scope_type == _SCOPE_PROPERTY_DRIFT:
        template = _PROPERTY_DRIFT_SENTENCES.get(
            drift.drift_type or "", "{name} no longer matches the tracking plan"
        )
        text = template.format(name=name)
        return f"{text} (${{{drift.drift_field}}})" if drift.drift_field else text
    if drift.scope_type == _SCOPE_VARIABLE_VALUE_DRIFT:
        prop = f"${{{drift.drift_field}}}" if drift.drift_field else name
        text = f"Property {prop} received values the tracking plan does not list"
        return f"{text}: {drift.sample_value}" if drift.sample_value else text
    if drift.scope_type == _SCOPE_DISTRIBUTION:
        return f"The mix of values in {name} shifted from usual"
    return _SCHEMA_DRIFT_SENTENCES.get(
        drift.drift_type or "", "The data behind {name} changed shape, not volume"
    ).format(name=name)


# A stale source and a lifecycle finding: what the line under the sentence
# details, said without its numbers, so the item does not print it twice.
_STATUS_SENTENCES = {
    AlertDriftType.source_late.value: "Data for {name} is late",
    AlertDriftType.source_overdue.value: "The {name} scan has not run on time",
    LIFECYCLE_KIND_SUNSET_OVERDUE: "{name} is past its sunset date and still arrives",
    LIFECYCLE_KIND_SUCCESSOR_SILENT: "{name} replaces a deprecated event but does not arrive",
}


def _status_sentence(drift: DriftLineFacts) -> str:
    name = drift.drift_field or "the scan"
    if drift.scope_type == _SCOPE_SOURCE_FRESHNESS:
        fallback = _STATUS_SENTENCES[AlertDriftType.source_late.value]
    else:
        fallback = "{name} needs attention in the tracking plan"
    return _STATUS_SENTENCES.get(drift.drift_type or "", fallback).format(name=name)


def summary_sentence(facts: SummaryFacts) -> str:
    """Build one unescaped plain-English sentence for ``${summary_sentence}``.

    Wording branches by finding kind (volume, percent metric in points, release
    regression, freshness or lifecycle status, or directionless drift) and
    appends owners. The caller escapes the result once for its message format.
    """
    scope_type = facts.drift.scope_type
    if scope_type == _SCOPE_RELEASE_REGRESSION:
        text = _release_sentence(facts)
    elif scope_type in (_SCOPE_SOURCE_FRESHNESS, _SCOPE_LIFECYCLE):
        text = _status_sentence(facts.drift)
    elif not scope_has_direction(scope_type):
        text = _drift_sentence(facts)
    elif scope_type == _SCOPE_METRIC:
        text = _metric_sentence(facts)
    else:
        text = _volume_sentence(facts)
    text = text.rstrip().removesuffix(".") + _owners_clause(facts.owners)
    return f"{text}."


def trim_alert_text(value: str | None, *, max_length: int = 500) -> str | None:
    """Cut alert text to ``max_length`` characters, ending in ``...`` when cut."""
    if value is None or len(value) <= max_length:
        return value
    return value[: max_length - 3] + "..."
