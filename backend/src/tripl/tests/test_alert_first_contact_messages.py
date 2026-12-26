"""The default alert and digest messages, read by someone who never chose tripl.

The analyst told "from now on you use this" often meets tripl first as one of
these messages, in a channel other projects post to as well. So the default
templates name the project first, keep the setter-up's words (rule, scan,
destination) on one line at the end, and close with what tripl is and what to
do. A template a user saved renders exactly as before.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from tripl.alert_templates import (
    ALERT_FOOTER_TEXT,
    ALERT_MESSAGE_FORMAT_PLAIN,
    ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
    render_footer_line,
)
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.alert_rule import AlertRule
from tripl.models.project import Project
from tripl.services.alerting.alert_owner_routing import OWNER_EMAIL_REASON, build_owner_email
from tripl.tests._alert_messages import _assert_strict_markdownv2
from tripl.tests._render_requests import render_request
from tripl.worker.tasks import alert_digest_send
from tripl.worker.tasks import alerts_messages as am

_ALL_FORMATS = (
    ALERT_MESSAGE_FORMAT_PLAIN,
    ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
)
# Every reserved MarkdownV2 character, an HTML tag, and Slack's three.
_HOSTILE = "a_b*c[d](e)~f`g>h#i+j-k=l|m{n}o.p!q\\r<b>&s"


def _item(
    name: str,
    direction: str,
    actual: float,
    expected: float,
    *,
    scope_type: str = "event",
) -> AlertDeliveryItem:
    return AlertDeliveryItem(
        id=uuid.uuid4(),
        delivery_id=uuid.uuid4(),
        scope_type=scope_type,
        scope_ref=f"ref-{name}",
        scope_name=name,
        bucket=datetime(2026, 11, 26, 10, tzinfo=UTC),
        direction=direction,
        actual_count=float(actual),
        expected_count=float(expected),
        absolute_delta=float(actual - expected),
        percent_delta=(abs(actual - expected) / expected * 100) if expected else 0.0,
        details_path="https://tripl.example/o/acme/p/shop/alerting?incident=1",
        monitoring_path=None,
    )


def _render(
    items: list[AlertDeliveryItem],
    *,
    destination_type: AlertDestinationType = AlertDestinationType.slack,
    message_format: str = ALERT_MESSAGE_FORMAT_PLAIN,
    message_template: str | None = None,
    project_name: str = "Shop",
    rule_name: str = "Checkout drops",
    digest: bool = False,
) -> str:
    destination = AlertDestination(
        id=uuid.uuid4(), project_id=uuid.uuid4(), type=destination_type, name="#alerts"
    )
    rule = AlertRule(
        id=uuid.uuid4(),
        destination_id=destination.id,
        name=rule_name,
        message_format=message_format,
        message_template=message_template,
    )
    delivery = AlertDelivery(
        id=uuid.uuid4(),
        project_id=destination.project_id,
        scan_config_id=uuid.uuid4(),
        destination_id=destination.id,
        rule_id=rule.id,
        channel=destination_type,
        matched_count=len(items),
    )
    delivery.items = items
    project = Project(id=delivery.project_id, name=project_name, slug="shop", description="")
    text = am._render_delivery_message(
        render_request(
            delivery,
            destination=destination,
            rule=rule,
            scan_name="Production events",
            project=project,
            digest=digest,
            project_timezone="UTC",
        ),
        message_format,
    )
    return text


def _drop() -> list[AlertDeliveryItem]:
    return [_item("checkout_completed", "drop", 12, 520)]


# ── the immediate alert ───────────────────────────────────────────────────


def test_the_default_alert_names_the_project_first_and_the_rule_last() -> None:
    lines = _render(_drop()).splitlines()

    assert lines[0] == "[tripl · Shop] 1 alerts"
    assert lines[1] == ""
    assert lines[2].startswith("- checkout_completed arrived 98% less often than usual")
    assert lines[3].startswith("  Event checkout_completed: down")
    assert "Rule: Checkout drops · Scan: Production events · Sent to slack: #alerts" in lines
    assert lines[-2:] == ["", ALERT_FOOTER_TEXT]
    assert not any(line.startswith("Project delivery via") for line in lines)


@pytest.mark.parametrize(
    "destination_type",
    [
        AlertDestinationType.slack,
        AlertDestinationType.telegram,
        AlertDestinationType.teams,
        AlertDestinationType.email,
    ],
)
def test_chat_and_email_destinations_end_with_what_tripl_is(
    destination_type: AlertDestinationType,
) -> None:
    assert _render(_drop(), destination_type=destination_type).endswith("\n\n" + ALERT_FOOTER_TEXT)


@pytest.mark.parametrize(
    "destination_type",
    [
        AlertDestinationType.webhook,
        AlertDestinationType.jira,
        AlertDestinationType.linear,
        AlertDestinationType.pagerduty,
    ],
)
def test_tickets_pages_and_webhooks_carry_no_footer(
    destination_type: AlertDestinationType,
) -> None:
    text = _render(_drop(), destination_type=destination_type)

    assert ALERT_FOOTER_TEXT not in text
    assert text.endswith(f"Sent to {destination_type.value}: #alerts")


@pytest.mark.parametrize("digest", [False, True])
def test_the_default_markdownv2_message_is_valid_with_hostile_names(digest: bool) -> None:
    text = _render(
        [_item(_HOSTILE, "drop", 0, 520), _item("new_event", "spike", 40, 0)],
        destination_type=AlertDestinationType.telegram,
        message_format=ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
        project_name=_HOSTILE,
        rule_name=_HOSTILE,
        digest=digest,
    )

    _assert_strict_markdownv2(text)
    # The footer's full stops and apostrophe arrive escaped, not raw.
    assert text.endswith(
        render_footer_line(
            AlertDestinationType.telegram.value, ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2
        )
    )
    assert "something breaks\\." in text


@pytest.mark.parametrize("digest", [False, True])
def test_html_and_slack_escape_the_project_name(digest: bool) -> None:
    html = _render(
        _drop(),
        destination_type=AlertDestinationType.telegram,
        message_format=ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
        project_name="<b>R&D</b>",
        digest=digest,
    )
    slack = _render(
        _drop(),
        message_format=ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
        project_name="<b>R&D</b>",
        digest=digest,
    )

    assert "<b>[tripl · &lt;b&gt;R&amp;D&lt;/b&gt;]" in html
    assert "*[tripl · &lt;b&gt;R&amp;D&lt;/b&gt;]" in slack


# ── templates a user saved ────────────────────────────────────────────────


@pytest.mark.parametrize("message_format", _ALL_FORMATS)
@pytest.mark.parametrize("digest", [False, True])
def test_a_saved_message_template_renders_exactly_as_before(
    message_format: str, digest: bool
) -> None:
    """No project name, no reordering and no footer is added to a template the
    user wrote: those come only from the defaults or from ``${footer_line}``."""
    saved = "ALERT ${rule_name} via ${channel}\n${items_text}"

    text = _render(_drop(), message_format=message_format, message_template=saved, digest=digest)

    assert text.startswith("ALERT Checkout drops via slack\n")
    assert "tripl watches" not in text
    assert "Shop" not in text


def test_a_saved_template_s_digest_keeps_its_headings_bare() -> None:
    """The group notes come with the default templates only."""
    items = [_item("paywall_v2_shown", "spike", 40, 0)]

    text = _render(items, message_template="${items_text}", digest=True)

    assert text.splitlines()[0] == "1 new"
    assert "usually a launch" not in text


def test_a_saved_template_can_ask_for_the_footer() -> None:
    text = _render(_drop(), message_template="${matched_count} alerts${footer_line}")

    assert text == f"1 alerts\n\n{ALERT_FOOTER_TEXT}"


# ── the digest ────────────────────────────────────────────────────────────


def test_the_digest_explains_the_new_and_drift_groups_only() -> None:
    items = [
        _item("checkout_completed", "drop", 12, 520),
        _item("banner_seen", "spike", 900, 300),
        _item("paywall_v2_shown", "spike", 40, 0),
        _item("plan_id", "spike", 10, 0, scope_type="schema"),
    ]

    lines = _render(items, digest=True).splitlines()

    assert lines[0].startswith("[tripl · Shop] 4 alerts")
    assert "1 down" in lines
    assert "1 up" in lines
    assert "1 drift (the data changed shape, not volume)" in lines
    assert "1 new (usually a launch, not a breakage)" in lines
    assert lines[-2:] == ["", ALERT_FOOTER_TEXT]


def test_a_digest_without_a_footer_ends_on_its_last_item() -> None:
    text = _render(_drop(), destination_type=AlertDestinationType.webhook, digest=True)

    assert not text.endswith("\n")
    assert text.splitlines()[-1].startswith("  details: ")


def test_a_combined_digest_says_the_footer_once() -> None:
    footer = render_footer_line(AlertDestinationType.slack.value, ALERT_MESSAGE_FORMAT_PLAIN)
    sections = [f"[tripl · Shop] rule {index}\n- item{footer}" for index in range(3)]

    body = alert_digest_send._join_sections(sections, footer)

    assert body.count(ALERT_FOOTER_TEXT) == 1
    assert body.endswith(footer)
    assert body.count("[tripl · Shop]") == 3


def test_a_combined_digest_keeps_the_footer_when_the_last_rule_has_a_saved_template() -> None:
    footer = render_footer_line(AlertDestinationType.slack.value, ALERT_MESSAGE_FORMAT_PLAIN)

    body = alert_digest_send._join_sections([f"default{footer}", "saved"], footer)

    assert body == f"default\n\nsaved{footer}"


def test_the_ai_note_goes_above_the_footer() -> None:
    footer = render_footer_line(AlertDestinationType.slack.value, ALERT_MESSAGE_FORMAT_PLAIN)

    text = am._append_ai_explanation(f"items{footer}", "late data", ALERT_MESSAGE_FORMAT_PLAIN)

    assert text == f"items\n\nAI: late data{footer}"
    # So a combined digest still says the footer once.
    body = alert_digest_send._join_sections([text, text], footer)
    assert body.count(ALERT_FOOTER_TEXT) == 1


def test_the_ai_note_is_appended_where_there_is_no_footer() -> None:
    text = am._append_ai_explanation("items", "late data", ALERT_MESSAGE_FORMAT_PLAIN)

    assert text == "items\n\nAI: late data"


def test_split_telegram_parts_carry_the_footer_on_the_last_only() -> None:
    footer = render_footer_line(AlertDestinationType.telegram.value, ALERT_MESSAGE_FORMAT_PLAIN)
    parts: list[tuple[str, list[AlertDeliveryItem]]] = [
        (f"part {index}{footer}", []) for index in range(3)
    ]

    texts = [text for text, _items in am._footer_on_last_part(parts, ALERT_MESSAGE_FORMAT_PLAIN)]

    assert texts == ["part 0", "part 1", f"part 2{footer}"]


def test_a_combined_digest_without_a_footer_joins_as_before() -> None:
    assert alert_digest_send._join_sections(["a", "b"], "") == "a\n\nb"


# ── the owner email ───────────────────────────────────────────────────────


def test_the_owner_email_says_why_it_arrived_before_the_alerts() -> None:
    _subject, body = build_owner_email(
        project_name="Shop",
        owner_name="Ann",
        title="1 alert",
        headline="checkout_completed dropped",
        items_text="- checkout_completed: 12 vs 520",
        link="https://tripl.example/o/acme/p/shop/alerting",
    )

    reason = body.index(OWNER_EMAIL_REASON)
    assert body.startswith("Hi Ann,\n\n" + OWNER_EMAIL_REASON + " Project: Shop.")
    assert reason < body.index("checkout_completed dropped")
    assert body.rstrip().endswith("or ask an editor of the project to.")


# ── the weekly summary ────────────────────────────────────────────────────


def test_the_weekly_summary_links_the_project_when_the_instance_has_a_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project: Any = SimpleNamespace(slug="shop")
    monkeypatch.setattr(
        am.app_settings_service,
        "get_runtime_config_sync",
        lambda _session: SimpleNamespace(app_base_url="https://tripl.example/"),
    )
    monkeypatch.setattr(am, "_org_slug_of", lambda _project, _session=None: "acme")

    assert am._plan_digest_link_lines(None, project) == [  # type: ignore[arg-type]
        "Open the project: https://tripl.example/o/acme/p/shop"
    ]


def test_the_weekly_summary_prints_no_broken_link_without_a_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project: Any = SimpleNamespace(slug="shop")
    monkeypatch.setattr(
        am.app_settings_service,
        "get_runtime_config_sync",
        lambda _session: SimpleNamespace(app_base_url=""),
    )
    monkeypatch.setattr(am, "_org_slug_of", lambda _project, _session=None: "acme")

    assert am._plan_digest_link_lines(None, project) == []  # type: ignore[arg-type]
