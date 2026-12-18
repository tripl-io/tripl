from __future__ import annotations

import html
import re
import uuid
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

# ``${percent_delta_label}`` rather than a bare ``${percent_delta}%``: the label
# carries its own unit, so it can say "no baseline" where a percentage has
# nothing to divide by. For every item that HAS a baseline it renders exactly the
# text these templates produced before (see ``format_percent_delta``).
#
# ``${expected_basis}`` sits ON the expected number rather than a line below it.
# One scope computes ``expected`` differently from every other: a release
# regression's expectation is the PREVIOUS release's share of the scope applied
# to the NEW release's own volume, so it shrinks when adoption is low and the
# comparison is share-against-share. Printed bare next to ``actual``, it reads
# as a raw count of the same thing, and the first question a reader asks is
# "so what if it's lower, not everyone updated yet?" — an objection the
# normalization has already answered. The qualifier renders empty for every
# other scope, so nothing else moves.
#
# ``${summary_sentence}`` leads each item: the same facts said once as a
# sentence, for the reader who did not set the rule up. The numbers line under
# it stays for the reader who did. Only these immediate defaults carry it; the
# digest keeps its one-line items, and a template a user saved is never changed.
DEFAULT_ALERT_ITEMS_TEMPLATES: dict[str, str] = {
    ALERT_MESSAGE_FORMAT_PLAIN: (
        "- ${summary_sentence}\n"
        "  ${scope_label} ${scope_name}: ${direction_label}, "
        "actual=${actual_count}, expected=${expected_count}${expected_basis}, "
        "delta=${absolute_delta} (${percent_delta_label})"
        "${drift_line}${details_line}${monitoring_line}${attribution_line}"
        "${top_movers_line}${sparkline_line}"
    ),
    ALERT_MESSAGE_FORMAT_SLACK_MRKDWN: (
        "- ${summary_sentence}\n"
        "  ${scope_label} ${scope_name}: ${direction_label}, "
        "actual=${actual_count}, expected=${expected_count}${expected_basis}, "
        "delta=${absolute_delta} (${percent_delta_label})"
        "${drift_line}${details_line}${monitoring_line}${attribution_line}"
        "${top_movers_line}${sparkline_line}"
    ),
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML: (
        "- ${summary_sentence}\n"
        "  ${scope_label} ${scope_name}: ${direction_label}, "
        "actual=${actual_count}, expected=${expected_count}${expected_basis}, "
        "delta=${absolute_delta} (${percent_delta_label})"
        "${drift_line}${details_line}${monitoring_line}${attribution_line}"
        "${top_movers_line}${sparkline_line}"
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

# A drift's default item: its scope, then the drift line that says what changed.
# No direction and no counts, because a drift has neither (``DIRECTIONLESS_SCOPES``):
# printed through the template above, a distribution drift read "up,
# actual=1200, expected=1200, delta=0 (0.0%)" — two windows' row counts and a
# direction its row carries only for the rule's Spikes toggle. Used where the
# rule keeps the default items template; a custom one renders drifts too.
DEFAULT_DRIFT_ALERT_ITEMS_TEMPLATES: dict[str, str] = {
    ALERT_MESSAGE_FORMAT_PLAIN: (
        "- ${summary_sentence}\n"
        "  ${scope_label} ${scope_name}${drift_line}${details_line}${monitoring_line}"
    ),
    ALERT_MESSAGE_FORMAT_SLACK_MRKDWN: (
        "- ${summary_sentence}\n"
        "  ${scope_label} ${scope_name}${drift_line}${details_line}${monitoring_line}"
    ),
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML: (
        "- ${summary_sentence}\n"
        "  ${scope_label} ${scope_name}${drift_line}${details_line}${monitoring_line}"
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
    "scan_name": "Scan config name",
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

# ── Digest rendering ──────────────────────────────────────────────────────
#
# A scheduled digest is a different reading task from an immediate alert. An
# immediate alert is ONE thing that just happened and the reader is being
# interrupted; a digest is twenty-four things that happened since yesterday and
# the reader is triaging over coffee. The verbose default answers the first
# question well and the second one badly: measured on a real production
# delivery it spends 317 characters per item, 186 of them on a raw details URL
# printed on its own line, so 24 items is ~8,150 characters of mostly URL.
#
# These templates are used ONLY when the delivery is a digest AND the operator
# has not saved a template of their own. A custom template always wins, and the
# immediate path never sees these at all.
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

# One line per item, and it must STAY one line: no variable here may carry a
# newline. ``${top_movers_line}``, ``${attribution_line}`` and ``${sparkline_line}``
# are deliberately absent because all three are built with a leading "\n  " —
# three breakdown movers
# per line across 24 items is not a scanning surface, it is what the page
# behind the link is for. ``${sparkline}`` (newline-free) carries the trend.
#
# ``${direction_arrow}`` leads the line rather than trailing it: with the items
# grouped, direction is otherwise carried only by the group heading, and a
# reader who scrolls past the heading loses it entirely.
#
# ``${span_label}`` follows it. A digest is up to a day behind its data and
# one scope can fire more than once in it, so without a time two lines about one
# event ("0 vs 520.8" under down, "581 vs 110.4" under up) read as a
# contradiction rather than as a drop and the spike an hour after it.
#
# It is a span, not a bucket, because one line stands for one incident however
# many hours it lasted: "14:00–16:00 (3h)". The numbers are the PEAK bucket's,
# and ``${peak_label}`` (", peak 15:00") names it whenever the line covers more
# than one bucket; ``${episodes_label}`` (" · 2 episodes") says the scope fired
# in separate runs inside the window, the span being the latest one. For a
# single-bucket incident the span IS ``${bucket_label}`` and the other two are
# empty, so that line reads exactly as it did before. A custom template that
# still says ``${bucket_label}`` keeps working and names the peak bucket, the
# one its numbers belong to.
# ``${scope_timeline}`` is the cross-reference between those two lines, which
# sit under different headings; it is empty for every other scope.
#
# ``${recurrence}`` closes the line when the incident was delivered before:
# " · recurring: 34 deliveries since Aug 8". A digest reads like one incident
# under one headline, and without the mark a scope that has fired every day for
# months looks exactly as new as one that broke this morning.
#
# MarkdownV2 escapes the literal parentheses: Telegram rejects the whole message
# over a single unescaped reserved character.
DIGEST_ALERT_ITEMS_TEMPLATES: dict[str, str] = {
    ALERT_MESSAGE_FORMAT_PLAIN: (
        "${direction_arrow} ${span_label} ${scope_name} ${actual_count} vs ${expected_count} "
        "(${percent_delta_label})${peak_label}${episodes_label}${scope_timeline}${recurrence}"
        "${details_line}"
    ),
    ALERT_MESSAGE_FORMAT_SLACK_MRKDWN: (
        "${direction_arrow} ${span_label} ${scope_link} ${actual_count} vs ${expected_count} "
        "(${percent_delta_label})${peak_label}${episodes_label}${scope_timeline}${recurrence}"
    ),
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML: (
        "${direction_arrow} ${span_label} ${scope_link} ${actual_count} vs ${expected_count} "
        "(${percent_delta_label})${peak_label}${episodes_label}${scope_timeline}${recurrence}"
    ),
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2: (
        "${direction_arrow} ${span_label} ${scope_link} ${actual_count} vs ${expected_count} "
        "\\(${percent_delta_label}\\)${peak_label}${episodes_label}${scope_timeline}"
        "${recurrence}"
    ),
}

# A drift in a digest: its kind and scope, under the drift group's heading
# (``alerts_messages._digest_groups``). No "actual vs expected": for a drift
# those are row counts, not what changed — the link carries that. The time,
# like every digest line's, so the drift group reads in the same clock.
DIGEST_DRIFT_ALERT_ITEMS_TEMPLATES: dict[str, str] = {
    ALERT_MESSAGE_FORMAT_PLAIN: (
        "${direction_arrow} ${bucket_label} ${scope_label} ${scope_name}${recurrence}"
        "${details_line}"
    ),
    ALERT_MESSAGE_FORMAT_SLACK_MRKDWN: (
        "${direction_arrow} ${bucket_label} ${scope_label} ${scope_link}${recurrence}"
    ),
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML: (
        "${direction_arrow} ${bucket_label} ${scope_label} ${scope_link}${recurrence}"
    ),
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2: (
        "${direction_arrow} ${bucket_label} ${scope_label} ${scope_link}${recurrence}"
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
    """Escape a URL for the href/target slot, which is NOT the label slot.

    The two slots have different rules and using ``escape_alert_value`` for both
    corrupts one of them. In MarkdownV2 the LABEL escapes ``_ * [ ] ( )`` and
    the URL must NOT — a backslash inside the parentheses is sent literally and
    the link 404s. In HTML the href needs the same entity escaping as text
    (``&`` in a query string above all), so it shares the escaper. Slack wraps
    ``<url|label>`` and needs the url's ``<`` ``>`` ``&`` escaped but nothing
    else.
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
    """Bold an ALREADY-ESCAPED string.

    Escape first, then wrap — never the other way round. Wrapping first and
    escaping the result turns the markup itself into literal text; escaping a
    string that already contains the wrapper does the same. A group heading is
    the one string in a digest body that is built at runtime rather than pulled
    from an item field, and it is exactly where that has been got wrong before:
    ``variable_value_drift drops`` carries two underscores, which MarkdownV2
    reads as a nested italic entity.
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
    if normalized_template is not None:
        unknown_variables = sorted(
            {
                match.group(1)
                for match in _ALERT_TEMPLATE_VAR_RE.finditer(normalized_template)
                if match.group(1) not in ALERT_TEMPLATE_VARIABLES
            }
        )
        if unknown_variables:
            raise ValueError(
                "Unknown placeholders in the message template: "
                + ", ".join("${" + name + "}" for name in unknown_variables)
            )

    normalized_items_template = normalize_message_template(items_template)
    if normalized_items_template is not None:
        unknown_item_variables = sorted(
            {
                match.group(1)
                for match in _ALERT_TEMPLATE_VAR_RE.finditer(normalized_items_template)
                if match.group(1) not in ALERT_ITEM_TEMPLATE_VARIABLES
            }
        )
        if unknown_item_variables:
            raise ValueError(
                "Unknown placeholders in the item template: "
                + ", ".join("${" + name + "}" for name in unknown_item_variables)
            )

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
    """Escape a finished plain-format message for Slack.

    Slack treats ``&``, ``<`` and ``>`` as control characters (``<!channel>``,
    ``<@U123>``, ``<url|label>``) and its docs give no exemption for
    ``mrkdwn: false``. The plain format escapes nothing per value, so this runs
    once on the whole message at send time, where the destination is known.
    Mrkdwn messages are already escaped per value and must not go through here.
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
    """Percent-aware rendering for metric-scope alert values.

    Catalog metrics with unit ``%`` store fractions (0.08 == 8%), so scale by
    100 and suffix ``%`` using the same integral/fractional rules as the shared
    stringifier ("8%" integral, "8.3%" fractional). Any other unit returns the
    value unchanged so downstream stringifying/escaping behaves exactly as
    before. Rounding absorbs binary float noise (0.08 * 100 == 8.000...002).
    """
    if unit != METRIC_UNIT_PERCENT:
        return value
    scaled = round(float(value) * 100, 10)
    return f"{_stringify_alert_value(scaled)}%"


def has_baseline(expected_count: float) -> bool:
    """Was there an expectation to divide by?

    ZERO is the no-baseline condition, and it is the ONLY one. The percent gate
    deliberately admits anomalies with no baseline at all — a
    scope resuming after an outage, an event firing for the first time, a schema
    drift — and every one of those arrives with ``expected_count`` exactly 0. The
    stored ``percent_delta`` is a 0.0 placeholder for them, because the ratio is
    undefined and the column is NOT NULL; emitting it reported the largest
    possible relative move as the smallest.

    A NEGATIVE expectation is a REAL baseline. A ``fact`` sum/avg/min/max over a
    signed column, or a ``sql`` level that legitimately sits below zero, has a
    level of -100 that is exactly as substantial as one of +100; the detector
    scores that series on magnitude
    (``anomaly_detector._clears_volume_gate``) and the matcher fires on it the
    same way (``alerting_matching.rule_matches_anomaly``: ``abs(expected)``
    against ``min_expected_count``, ``absolute_delta / abs(expected)`` against
    ``min_percent_delta``). A reader still asking
    ``expected_count > 0`` therefore prints "no baseline" over the very number
    that made the rule fire — the renderer contradicting the matcher.

    It is one function rather than the same expression repeated per reader
    because the repetition is exactly how the signed fix reached the matcher and
    the payload builder and left the renderers behind. Every backend surface that
    decides "was there a baseline" must route through here.
    """
    return expected_count != 0


def percent_delta_of(actual_count: float, expected_count: float) -> float:
    """The ``percent_delta`` stored for one signal: the SIZE of the move.

    THE definition, and the only one. ``dispatch._create_deliveries`` writes
    ``AlertDeliveryItem.percent_delta`` from it, ``alert_payload`` freezes the
    same number into ``AlertDelivery.payload_snapshot``, the simulator's
    ``SimulatedRuleFiring`` (``alerting_service.simulate_rule``) replays it, and
    the demo builder seeds it — so the simulator cannot disagree with the thing
    it simulates and one delivery cannot disagree with itself. Each of those was
    once a separate copy of this expression, which is how the signed fix
     reached some of them and not others; add a writer, call
    this, do not re-derive the ratio.

    Both numerator and divisor are MAGNITUDES, so the ratio stays a size instead
    of flipping sign with the level: -3 -> -9 is a 200% move, the same as
    3 -> 9. Direction is carried by ``direction``/``actual_count`` and never by
    this field. With no baseline (:func:`has_baseline`) the ratio is undefined
    and the frozen 0.0 placeholder is returned; every OUTBOUND encoding of it
    goes through :func:`format_percent_delta` or :func:`percent_delta_or_none`,
    which name the placeholder rather than print it.
    """
    if not has_baseline(expected_count):
        return 0.0
    return abs(actual_count - expected_count) / abs(expected_count) * 100


def format_percent_delta(percent_delta: float, expected_count: float, *, spec: str = ".1f") -> str:
    """The percent parenthetical for one alert item, unit included.

    :func:`has_baseline` is the exact condition under which the stored number was
    computed (:func:`percent_delta_of`, which is what ``dispatch`` and
    ``alert_payload`` call), so the label and the number can never disagree
    about whether there was a baseline. Without a baseline the absolute
    delta stands on its own for that class, and the default item templates
    already print it.

    ``spec`` is the float format the caller wants around it: the item templates
    use ".1f", the AI prompt "+.0f".
    """
    if has_baseline(expected_count):
        return f"{percent_delta:{spec}}%"
    return NO_BASELINE_LABEL


def percent_delta_or_none(percent_delta: float, expected_count: float) -> float | None:
    """The machine-readable twin of :func:`format_percent_delta`.

    Same gate, same fact, different encoding: a human reading an alert is told
    the words ``no baseline``; a program parsing JSON is handed ``null``. What
    neither may be handed is the stored ``0.0`` placeholder, because a consumer
    cannot tell it apart from a real "no change" — and the class it hides is
    exactly the loudest one, a scope firing from nothing or resuming after an
    outage. ``expected_count`` travels beside it in every payload
    and corroborates the null, but a consumer that only reads this field must
    still not be misled by it.

    Callers keep the stored column as it is: ``AlertDeliveryItem.percent_delta``
    is NOT NULL and holds frozen history, so the placeholder stays there and only
    the outbound encodings change.
    """
    if has_baseline(expected_count):
        return percent_delta
    return None


# ── ${scope_label} and ${drift_line}: one wording, two renderers ───────────
#
# Two code paths render an alert item and they must word it identically. The
# worker renders a DELIVERED ``AlertDeliveryItem``
# (``alerts_messages._build_item_template_context``); the rule simulator
# renders a SIMULATED ``SimulatedRuleFiring``
# (``alerting_rendering.render_firing_item``), and the simulator exists so an
# operator can read what a rule WOULD send before pointing it at a live
# channel. Each used to build these two strings itself and the copies drifted:
# for one schema drift the worker wrote "drift: type_changed amount
# sample=9.99" where the preview wrote "drift: type_changed: amount — e.g.
# 9.99", so a rule tested in the simulator and then sent for real described the
# same firing two different ways. The label map had split the
# same way — only the worker's knew about release regressions.
#
# The WORKER's wording is the one kept in both cases. It is the text an
# operator actually receives, it is what website/docs/use/alerting.md
# ("Release-regression items") quotes, and adopting it moves only future
# previews; adopting the preview's would have rewritten production message text
# on every channel and every already-stored payload snapshot would disagree
# with the next send.
#
# The scope constants below come from ``MetricScopeType`` rather than from
# ``tripl.alerting_matching``: this module is the leaf that both the worker and
# the services layer import, and it stays below the matcher.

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


# The drift kinds: a change of shape, with no rise or fall to report. Their rows
# say ``direction="spike"`` only so a rule's Spikes toggle gates every drift the
# same way (``alerting_property_drift``), and their counts are two windows' row
# counts, or nothing, rather than the drift's size. The frontend's
# ``scopeHasDirection`` (``lib/alertStatus.ts``) names the same four.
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
    """Every fact ``${drift_line}`` is built from, named once.

    This field list IS the contract between the two renderers: a delivered
    ``AlertDeliveryItem`` and a simulated ``SimulatedRuleFiring`` each carry all
    of them, so neither side can render a line the other cannot. Adapters on
    both sides fill every field; the defaults exist so a test can state only the
    facts its case is about.

    ``window_from`` is filled by both adapters too, but only one family HAS
    one: a release regression is measured over the activation-anchored rollout
    overlap, so ``ReleaseRegression.window_from`` is NOT NULL, the send
    snapshots it onto ``AlertDeliveryItem.window_from`` and — since
    the replay learned to load those rows — the preview carries
    it through ``DriftAlertCandidate`` and ``SimulatedRuleFiring``. Every other
    scope's window IS its bucket and leaves it None, as does any item delivered
    before the column existed; that is what its only consumer, the
    rollout-overlap clause, drops out on.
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
    """``"51h"`` for the window this item was measured over, or None.

    ``bucket`` is the window's end and ``window_from`` its start. Every scope
    whose window IS its bucket, and any item delivered before the column
    existed, gets None and simply loses the clause. Release regressions are the
    one family that carries a window, and they carry it on BOTH sides since
    a simulated firing has it too, which is what lets the
    preview print the same "over the 51h rollout overlap" the delivered message
    prints. A span that rounds to under an hour returns None as well, rather
    than printing ``0h``.
    """
    if facts.window_from is None or facts.bucket is None:
        return None
    hours = round((facts.bucket - facts.window_from).total_seconds() / 3600)
    if hours < 1:
        return None
    return f"{hours}h"


def release_regression_basis(facts: DriftLineFacts) -> str:
    """The body of the "release:" line: which build, over what window, vs what.

    Naming the build is not enough. ``expected`` for a release regression is
    ``total_new * share_prev`` — the PREVIOUS release's share of this scope
    applied to the NEW release's own volume over the rollout-overlap window —
    so it is not a count of the same thing as ``actual`` and the ``%`` beside
    it is already ``1 - share_new/share_prev``, i.e. the share-for-share drop.
    Printed bare, the pair reads as "the count halved", and the first reply is
    "so what, the release only just rolled out" — an objection the
    normalization has already priced in, because a smaller adopting cohort
    shrinks ``total_new`` and shrinks ``expected`` with it.

    So the line states that the expectation was built FROM the new release's
    own volume. That single fact is what kills the misreading; the window is
    corroboration. Costs ~117 UTF-16 units over the old line, well inside the
    per-item budget that keeps a full 8-item Telegram delivery in one message.

    Public because the AI-explanation prompt quotes the same clause it renders
    (``alerts_messages._append_ai_explanation``): without it the model writes
    the note from the raw counts alone and re-teaches the reading this sentence
    exists to remove.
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
    """``"Data late: <scan> — newest event 7h ago (expected within 3h)"``.

    Built from the shared drift columns the worker fills
    (``signals._get_source_freshness_candidates``): status -> ``drift_type``
    (``source_late`` / ``source_overdue``),
    scan name -> ``drift_field``, the lag clause -> ``sample_value``.
    """
    headline = _FRESHNESS_STATUS_LABELS.get(facts.drift_type or "", "Data late")
    scan = facts.drift_field or "scan"
    if facts.sample_value:
        return f"{headline}: {scan} \u2014 {facts.sample_value}"
    return f"{headline}: {scan}"


# Lifecycle finding kinds (GH #258) -> headline. The kind rides ``drift_type``
# (``AlertDriftType.sunset_overdue`` / ``successor_silent``, the same values as
# ``LifecycleFindingKind``).
LIFECYCLE_KIND_SUNSET_OVERDUE = AlertDriftType.sunset_overdue.value
LIFECYCLE_KIND_SUCCESSOR_SILENT = AlertDriftType.successor_silent.value
_LIFECYCLE_KIND_LABELS = {
    LIFECYCLE_KIND_SUNSET_OVERDUE: "Sunset overdue",
    LIFECYCLE_KIND_SUCCESSOR_SILENT: "Successor silent",
}


def lifecycle_line(facts: DriftLineFacts) -> str:
    """``"Sunset overdue: signup still receives 1,240/day, sunset 2026-09-01"``.

    Built from the shared drift columns ``lifecycle_alerts`` fills: kind ->
    ``drift_type``, the event the message names -> ``drift_field``, the rendered
    "<event> <what is wrong>" clause -> ``sample_value``.
    """
    headline = _LIFECYCLE_KIND_LABELS.get(facts.drift_type or "", "Event lifecycle")
    if facts.sample_value:
        return f"{headline}: {facts.sample_value}"
    if facts.drift_field:
        return f"{headline}: {facts.drift_field}"
    return headline


# Property drift kinds (F23, #306) -> headline, most serious first. The kind
# rides ``drift_type`` (``AlertDriftType.missing_required`` / ``type_change`` /
# ``new_property``, the same values as ``PropertyDriftKind``). A required
# property going missing and a type change break consumers of the event; a new
# property is the plan falling behind the data.
_PROPERTY_DRIFT_KIND_LABELS = {
    AlertDriftType.missing_required.value: "Missing required property",
    AlertDriftType.type_change.value: "Property type changed",
    AlertDriftType.new_property.value: "New property",
}


def property_drift_line(facts: DriftLineFacts) -> str:
    """``"Missing required property ${plan}: on 40% of rows, required on 95%"``.

    Built from the shared drift columns ``alerting_property_drift`` fills:
    kind -> ``drift_type``, the property -> ``drift_field``, what the scan saw
    -> ``sample_value``.
    """
    headline = _PROPERTY_DRIFT_KIND_LABELS.get(facts.drift_type or "", "Property drift")
    subject = f"{headline} ${{{facts.drift_field}}}" if facts.drift_field else headline
    return f"{subject}: {facts.sample_value}" if facts.sample_value else subject


def build_drift_line(facts: DriftLineFacts) -> str:
    """``${drift_line}`` for one item — leading ``"\\n  "`` included, or ``""``.

    Three scopes reuse the same three drift columns to say three different
    things, so the placeholder is one variable with three wordings:

    * a release regression reads version -> ``drift_field``, kind ->
      ``drift_type``, previous release -> ``sample_value`` and renders the
      ``release:`` basis sentence;
    * a value drift reads variable -> ``drift_field`` and the sampled novel
      values -> ``sample_value``;
    * everything that has drift columns at all — schema and distribution drift
      — space-joins whichever of the three it has.

    Returns the empty string when there is nothing to say, which is the normal
    case: a count anomaly carries no drift columns, and the default item
    templates place ``${drift_line}`` so that an empty one leaves no blank line.
    The caller escapes the result as a whole, once, for its message format.
    """
    if facts.scope_type == _SCOPE_RELEASE_REGRESSION:
        return f"\n  release: {release_regression_basis(facts)}"
    if facts.scope_type == _SCOPE_SOURCE_FRESHNESS:
        return f"\n  {source_freshness_line(facts)}"
    if facts.scope_type == _SCOPE_LIFECYCLE:
        return f"\n  {lifecycle_line(facts)}"
    if facts.scope_type == _SCOPE_PROPERTY_DRIFT:
        return f"\n  {property_drift_line(facts)}"
    if facts.scope_type == _SCOPE_VARIABLE_VALUE_DRIFT:
        observed_clause = f" observed {facts.sample_value}" if facts.sample_value else ""
        return f"\n  value drift: ${{{facts.drift_field}}}{observed_clause}"
    drift_parts = [
        facts.drift_type or "",
        facts.drift_field or "",
        f"sample={facts.sample_value}" if facts.sample_value else "",
    ]
    drift_text = " ".join(part for part in drift_parts if part)
    return f"\n  drift: {drift_text}" if drift_text else ""


# ── ${summary_sentence}: the item said once, in plain English ─────────────
#
# The default immediate item leads with this sentence. Its reader is often the
# analyst who did not set the rule up and meets tripl as this message, for whom
# "Event checkout_open: down, actual=600, expected=1000, delta=400 (40.0%)" is
# five facts to assemble; the sentence is those facts assembled. Built here, in
# the leaf both renderers import, so the rule simulator's preview and the send
# say the same thing about the same firing.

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
    """``${summary_sentence}``: one plain-English sentence for one item, unescaped.

    e.g. "checkout_open arrived 40% less often than usual between 14:00 and
    15:00 (owner: Ann)." Worded per kind of finding: a fall or rise in volume,
    a scope with no baseline yet, a catalog metric (in points when its unit is
    a percentage), a release regression, a stale source, a lifecycle finding
    and the drift kinds, which changed shape rather than volume. The caller
    escapes the result once for its message format.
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
