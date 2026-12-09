"""When each digest line happened, and what one window's incidents say together.

The case these pin is a real production digest (an iOS app, Nov 26 10:00 –
Nov 27 06:00 Europe/Moscow). It listed ``custom_price_middle_choose`` under
"3 down" (0 vs 520.8) and under "8 up" (581 vs 110.4) with no time on either
line, so the reader saw a contradiction and could not tell which came first.
The AI note, which had only the numbers, guessed a release; the shape — a drop
to zero, then a spike of the same size an hour later beside a handful of
unrelated scopes spiking in that same hour — is what late data looks like.

The incident buckets below are a reconstruction: the digest showed none, which
is the bug. Everything else (names, numbers, percentages, incident ids, order)
is the digest as delivered.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from html import unescape
from types import SimpleNamespace
from typing import Any

import pytest

from tripl.alert_templates import (
    ALERT_FOOTER_TEXT,
    ALERT_ITEM_TEMPLATE_VARIABLES,
    ALERT_MESSAGE_FORMAT_PLAIN,
    ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
    get_digest_items_template,
    validate_template_configuration,
)
from tripl.alert_timeline import (
    bucket_clock,
    find_catch_ups,
    find_shared_spikes,
)
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.alert_rule import AlertRule
from tripl.models.project import Project
from tripl.schemas.alerting import SimulatedRuleFiring
from tripl.services.alerting_rendering import render_firing_item
from tripl.worker.tasks import alerts_messages as am

_ALL_FORMATS = (
    ALERT_MESSAGE_FORMAT_PLAIN,
    ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
)
_MOSCOW = "Europe/Moscow"


def _url(incident: str) -> str:
    return f"https://tripl.example/p/windy-ios/alerting?incident={incident}"


# (name, direction, actual, expected, percent, incident, UTC bucket)
_WINDY_IOS = [
    ("custom_price_middle_choose", "drop", 0, 520.8, 100.0, "18eb9f62", (26, 10)),
    ("custom_price_low_choose", "drop", 0, 87.3, 100.0, "4610c252", (26, 7)),
    ("custom_price_high_choose", "drop", 0, 83.3, 100.0, "e56b054e", (26, 10)),
    ("custom_price_middle_choose", "spike", 581, 110.4, 426.3, "27d5b638", (26, 11)),
    ("custom_price_high_choose", "spike", 452, 89.2, 406.7, "e2ec356b", (26, 11)),
    ("map_show_buoy_details", "spike", 278, 102.1, 172.2, "323f0771", (26, 11)),
    ("spot_bento_cube_seen_waves", "spike", 154, 69.1, 122.9, "658515f8", (26, 11)),
    ("community_post_seen", "spike", 112, 54.2, 106.8, "f39ad29b", (27, 3)),
    ("map_show_meteo_details", "spike", 207, 100.6, 105.9, "45434629", (26, 11)),
    ("meteostation_wind_chart_scroll", "spike", 453, 220.9, 105.1, "7bc48b3c", (26, 11)),
    ("map_close_settings", "spike", 117, 57.9, 102.2, "a1f8ca57", (26, 11)),
]


def _item(
    name: str,
    direction: str,
    actual: float,
    expected: float,
    *,
    bucket: datetime,
    percent: float | None = None,
    incident: str = "0",
    scope_ref: str | None = None,
    scope_type: str = "event",
) -> AlertDeliveryItem:
    return AlertDeliveryItem(
        id=uuid.uuid4(),
        delivery_id=uuid.uuid4(),
        scope_type=scope_type,
        scope_ref=scope_ref or f"ref-{name}",
        scope_name=name,
        bucket=bucket,
        direction=direction,
        actual_count=float(actual),
        expected_count=float(expected),
        absolute_delta=float(actual - expected),
        percent_delta=(percent if percent is not None else abs(actual - expected) / expected * 100),
        details_path=_url(incident),
        monitoring_path=None,
    )


def _windy_items() -> list[AlertDeliveryItem]:
    return [
        _item(
            name,
            direction,
            actual,
            expected,
            percent=percent,
            incident=incident,
            bucket=datetime(2026, 11, day, hour, tzinfo=UTC),
        )
        for name, direction, actual, expected, percent, incident, (day, hour) in _WINDY_IOS
    ]


def _fixtures(
    items: list[AlertDeliveryItem], message_format: str, items_template: str | None = None
) -> dict[str, Any]:
    destination = AlertDestination(
        id=uuid.uuid4(), project_id=uuid.uuid4(), type=AlertDestinationType.slack, name="#a"
    )
    rule = AlertRule(
        id=uuid.uuid4(),
        destination_id=destination.id,
        name="iOS",
        message_format=message_format,
        items_template=items_template,
    )
    delivery = AlertDelivery(
        id=uuid.uuid4(),
        project_id=destination.project_id,
        scan_config_id=uuid.uuid4(),
        destination_id=destination.id,
        rule_id=rule.id,
        channel=AlertDestinationType.slack,
        matched_count=len(items),
    )
    delivery.items = items
    project = Project(id=delivery.project_id, name="windy-ios", slug="windy-ios", description="")
    return {
        "delivery": delivery,
        "destination": destination,
        "rule": rule,
        "scan_name": "Snowplow Events (iOS)",
        "project": project,
    }


def _render_digest(
    items: list[AlertDeliveryItem],
    message_format: str,
    *,
    items_template: str | None = None,
    timezone: str = _MOSCOW,
    **extra: Any,
) -> str:
    text, _fmt = am._render_delivery_message(
        **_fixtures(items, message_format, items_template),
        digest=True,
        project_timezone=timezone,
        **extra,
    )
    return text


# ── the production digest, before and after ─────────────────────────────


def test_the_windy_ios_digest_says_when_and_ties_the_drop_to_its_spike() -> None:
    """The exact Slack body. Before, the two custom_price_middle_choose lines
    read "0 vs 520.8" and "581 vs 110.4" and nothing else."""
    text = _render_digest(_windy_items(), ALERT_MESSAGE_FORMAT_SLACK_MRKDWN)

    def link(incident: str, label: str) -> str:
        return f"<{_url(incident)}|{label}>"

    middle = (
        f" ↕ {link('18eb9f62', 'dropped at Nov 26 13:00')}, {link('27d5b638', 'spiked at 14:00')}"
    )
    high = (
        f" ↕ {link('e56b054e', 'dropped at Nov 26 13:00')}, {link('e2ec356b', 'spiked at 14:00')}"
    )
    assert text.splitlines() == [
        # The headline counts incidents per direction, after the project name.
        "*[tripl · windy-ios] 11 alerts · 3 down, 8 up"
        " · worst custom_price_middle_choose down 100%*",
        "Nov 26 10:00 – Nov 27 06:00 Europe/Moscow",
        "*3 down*",
        "▼ Nov 26 13:00 "
        f"{link('18eb9f62', 'custom_price_middle_choose')} 0 vs 520.8 (100.0%){middle}",
        f"▼ Nov 26 10:00 {link('4610c252', 'custom_price_low_choose')} 0 vs 87.3 (100.0%)",
        f"▼ Nov 26 13:00 {link('e56b054e', 'custom_price_high_choose')} 0 vs 83.3 (100.0%){high}",
        "",
        "*8 up*",
        "▲ Nov 26 14:00 "
        f"{link('27d5b638', 'custom_price_middle_choose')} 581 vs 110.4 (426.3%){middle}",
        f"▲ Nov 26 14:00 {link('e2ec356b', 'custom_price_high_choose')} 452 vs 89.2 (406.7%){high}",
        f"▲ Nov 26 14:00 {link('323f0771', 'map_show_buoy_details')} 278 vs 102.1 (172.2%)",
        f"▲ Nov 26 14:00 {link('658515f8', 'spot_bento_cube_seen_waves')} 154 vs 69.1 (122.9%)",
        f"▲ Nov 27 06:00 {link('f39ad29b', 'community_post_seen')} 112 vs 54.2 (106.8%)",
        f"▲ Nov 26 14:00 {link('45434629', 'map_show_meteo_details')} 207 vs 100.6 (105.9%)",
        "▲ Nov 26 14:00 "
        f"{link('7bc48b3c', 'meteostation_wind_chart_scroll')} 453 vs 220.9 (105.1%)",
        f"▲ Nov 26 14:00 {link('a1f8ca57', 'map_close_settings')} 117 vs 57.9 (102.2%)",
        # What tripl is and what to do, for the reader who never chose it.
        "",
        ALERT_FOOTER_TEXT,
    ]


# ── the time on each line ─────────────────────────────────────────────────


def test_one_day_window_lines_carry_the_time_alone_in_the_project_zone() -> None:
    items = [
        _item("checkout", "drop", 10, 100, bucket=datetime(2026, 11, 26, 0, tzinfo=UTC)),
        _item("login", "drop", 20, 100, bucket=datetime(2026, 11, 26, 5, tzinfo=UTC)),
    ]

    text = _render_digest(items, ALERT_MESSAGE_FORMAT_PLAIN)

    lines = text.splitlines()
    assert lines[1] == "Nov 26, 03:00–08:00 Europe/Moscow"
    assert "▼ 03:00 checkout 10 vs 100 (90.0%)" in lines
    assert "▼ 08:00 login 20 vs 100 (80.0%)" in lines


def test_the_date_appears_on_every_line_when_the_window_crosses_midnight_locally() -> None:
    """22:00 and 23:00 UTC are one UTC day but two Moscow days: the zone decides."""
    items = [
        _item("checkout", "drop", 10, 100, bucket=datetime(2026, 11, 26, 20, tzinfo=UTC)),
        _item("login", "drop", 20, 100, bucket=datetime(2026, 11, 26, 21, tzinfo=UTC)),
    ]

    lines = _render_digest(items, ALERT_MESSAGE_FORMAT_PLAIN).splitlines()

    assert lines[1] == "Nov 26 23:00 – Nov 27 00:00 Europe/Moscow"
    assert "▼ Nov 26 23:00 checkout 10 vs 100 (90.0%)" in lines
    assert "▼ Nov 27 00:00 login 20 vs 100 (80.0%)" in lines
    # And the same two buckets in UTC are one day, so no date.
    utc_lines = _render_digest(items, ALERT_MESSAGE_FORMAT_PLAIN, timezone="UTC").splitlines()
    assert "▼ 20:00 checkout 10 vs 100 (90.0%)" in utc_lines


def test_a_daily_bucket_shows_its_utc_date_alone() -> None:
    """A daily bucket is a UTC calendar day. Its midnight is not a moment, and
    converted to a zone west of Greenwich it would name the day before."""
    daily = _item("revenue", "drop", 10, 100, bucket=datetime(2026, 11, 26, 0, tzinfo=UTC))
    hourly = _item("login", "drop", 20, 100, bucket=datetime(2026, 11, 26, 18, tzinfo=UTC))

    text = _render_digest(
        [daily, hourly],
        ALERT_MESSAGE_FORMAT_PLAIN,
        timezone="America/Los_Angeles",
        bucket_intervals={daily.id: "1d", hourly.id: "1h"},
    )

    lines = text.splitlines()
    assert "▼ Nov 26 revenue 10 vs 100 (90.0%)" in lines
    # The daily bucket's midnight is no moment, so it does not stretch the
    # window: in Los Angeles it would fall on Nov 25 and date every line.
    assert lines[1] == "Nov 26, 10:00–10:00 America/Los_Angeles"
    assert "▼ 10:00 login 20 vs 100 (80.0%)" in lines


def test_a_metric_with_its_own_daily_interval_is_dated_in_an_hourly_scan() -> None:
    metric_id = uuid.uuid4()
    metric = _item(
        "arpu",
        "drop",
        1,
        2,
        bucket=datetime(2026, 11, 26, tzinfo=UTC),
        scope_type="metric",
        scope_ref=str(metric_id),
    )
    event = _item("login", "drop", 1, 2, bucket=datetime(2026, 11, 26, tzinfo=UTC))
    session = SimpleNamespace(
        execute=lambda _stmt: SimpleNamespace(all=lambda: [(metric_id, "1d")])
    )

    intervals = am.resolve_bucket_intervals(session, [metric, event], "1h")  # type: ignore[arg-type]

    assert intervals == {metric.id: "1d", event.id: "1h"}
    # Without a session (or for a metric with no interval) the scan's applies.
    assert am.resolve_bucket_intervals(None, [metric], "1h") == {metric.id: "1h"}


def test_an_unusable_zone_writes_utc_rather_than_raising() -> None:
    item = _item("a", "drop", 1, 2, bucket=datetime(2026, 11, 26, 9, tzinfo=UTC))

    assert bucket_clock([item], "Mars/Olympus_Mons").item_label(item) == "09:00"


def test_a_naive_bucket_is_read_as_utc() -> None:
    """SQLite hands back naive datetimes; PostgreSQL aware ones."""
    item = _item("a", "drop", 1, 2, bucket=datetime(2026, 11, 26, 9))

    assert bucket_clock([item], _MOSCOW).item_label(item) == "12:00"


# ── grouping: one scope reads as one story ────────────────────────────────


def test_one_scope_s_lines_sit_together_oldest_first() -> None:
    """Ranked by the scope's biggest move; its repeat follows it, not whatever
    ranked between them."""
    items = [
        _item("checkout", "drop", 50, 100, bucket=datetime(2026, 11, 26, 9, tzinfo=UTC)),
        _item("login", "drop", 30, 100, bucket=datetime(2026, 11, 26, 8, tzinfo=UTC)),
        _item("checkout", "drop", 0, 100, bucket=datetime(2026, 11, 26, 12, tzinfo=UTC)),
    ]

    ((heading, group),) = am._digest_groups(items)

    assert heading == "3 down"
    assert [(i.scope_name, i.bucket.hour) for i in group] == [
        ("checkout", 9),
        ("checkout", 12),
        ("login", 8),
    ]


def test_a_scope_that_dropped_and_spiked_keeps_a_line_in_each_group() -> None:
    """The headline counts incidents per direction, so the groups must too."""
    items = _windy_items()

    groups = am._digest_groups(items)

    assert [heading for heading, _ in groups] == ["3 down", "8 up"]
    assert "3 down, 8 up" in am._digest_headline(items, len(items))


def test_a_scope_that_moved_one_way_has_no_timeline() -> None:
    items = [
        _item("checkout", "drop", 50, 100, bucket=datetime(2026, 11, 26, 9, tzinfo=UTC)),
        _item("checkout", "drop", 0, 100, bucket=datetime(2026, 11, 26, 12, tzinfo=UTC)),
    ]

    text = _render_digest(items, ALERT_MESSAGE_FORMAT_PLAIN)

    assert "↕" not in text


def test_a_split_digest_still_names_the_spike_in_the_other_message() -> None:
    """``items`` is one message's share; the timeline is drawn from the whole."""
    items = _windy_items()
    drop = items[0]

    text = am._build_items_text(
        [drop],
        message_format=ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
        items_template=None,
        digest=True,
        clock=bucket_clock(items, _MOSCOW),
        timeline_items=items,
    )

    assert f'<a href="{_url("27d5b638")}">spiked at 14:00</a>' in text


def test_every_line_stays_one_line() -> None:
    for fmt in (
        ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
        ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
        ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
    ):
        text = _render_digest(_windy_items(), fmt)
        body = text.splitlines()[2:-2]
        # Two headings, eleven items, one blank line between the groups; then
        # a blank line and the footer.
        assert len(body) == 2 + 11 + 1, fmt
        assert text.splitlines()[-2] == "", fmt


# ── escaping, per format ──────────────────────────────────────────────────

# Every reserved MarkdownV2 character, an HTML tag, and Slack's three.
_HOSTILE = "a_b*c[d](e)~f`g>h#i+j-k=l|m{n}o.p!q\\r<b>&s"


def _hostile_pair() -> list[AlertDeliveryItem]:
    return [
        _item(
            _HOSTILE,
            "drop",
            0,
            520.8,
            incident="x(1)",
            bucket=datetime(2026, 11, 26, 10, tzinfo=UTC),
        ),
        _item(
            _HOSTILE,
            "spike",
            581,
            110.4,
            incident="y)2",
            bucket=datetime(2026, 11, 26, 11, tzinfo=UTC),
        ),
    ]


_MDV2_RESERVED = set("_*[]()~`>#+-=|{}.!\\")


def _assert_strict_markdownv2(text: str) -> None:
    """Fail on anything Telegram would refuse with "can't parse entities".

    Outside a link URL every reserved character must be backslash-escaped,
    except the markup this renderer emits: ``*`` bold pairs, ``[label](url)``
    and the default templates' `` `code` `` spans. Inside the URL only ``)`` and
    ``\\`` must be; inside a code span only `` ` `` and ``\\``.
    """
    bold_open = False
    in_label = False
    in_code = False
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\":
            assert index + 1 < len(text), "dangling backslash"
            index += 2
            continue
        if char == "`":
            in_code = not in_code
        elif in_code:
            pass
        elif char == "*":
            bold_open = not bold_open
        elif char == "[" and not in_label:
            in_label = True
        elif char == "]" and in_label:
            assert text[index + 1] == "(", f"label not followed by a URL at {index}"
            in_label = False
            index += 2
            while text[index] != ")":
                assert text[index] != "\\" or text[index + 1] in ")\\", "bad URL escape"
                index += 2 if text[index] == "\\" else 1
        else:
            assert char not in _MDV2_RESERVED, f"unescaped {char!r} at {index}: {text!r}"
        index += 1
    assert not bold_open, "unbalanced bold"
    assert not in_label, "unclosed link label"
    assert not in_code, "unclosed code span"


def test_the_validator_rejects_what_telegram_rejects() -> None:
    """Guard the guard: the template this change fixed sent a bare "(".."""
    with pytest.raises(AssertionError):
        _assert_strict_markdownv2("x 0 vs 1 (100\\.0%)")
    _assert_strict_markdownv2("*a* [b\\_c](https://x/y?z=\\)) \\(1\\.0%\\)")
    _assert_strict_markdownv2("Scan: `a.b (c)` \\. \\`")
    with pytest.raises(AssertionError):
        _assert_strict_markdownv2("Scan: `a.b")


def test_markdownv2_escapes_every_reserved_character_in_the_new_text() -> None:
    text = _render_digest(_hostile_pair(), ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2)

    _assert_strict_markdownv2(text)
    assert "\\(100\\.0%\\)" in text
    assert "[dropped at 13:00](https://tripl.example/p/windy-ios/alerting?incident=x(1%29)" in text
    assert "[spiked at 14:00](https://tripl.example/p/windy-ios/alerting?incident=y%292)" in text


def test_the_real_digest_is_valid_markdownv2() -> None:
    _assert_strict_markdownv2(
        _render_digest(
            _windy_items(), ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2, ai_explanation="a.b (c)"
        )
    )


def test_html_escapes_the_name_and_links_both_incidents() -> None:
    text = _render_digest(_hostile_pair(), ALERT_MESSAGE_FORMAT_TELEGRAM_HTML)

    assert "<b>&s" not in text
    assert "&lt;b&gt;&amp;s" in text
    assert f'<a href="{_url("x(1)")}">dropped at 13:00</a>, ' in text
    visible = unescape(re.sub(r"</?[a-zA-Z][^>]*>", "", text))
    assert f"▼ 13:00 {_HOSTILE} 0 vs 520.8 (100.0%) ↕ dropped at 13:00, spiked at 14:00" in visible


def test_slack_escapes_its_three_characters_and_keeps_the_links() -> None:
    text = _render_digest(_hostile_pair(), ALERT_MESSAGE_FORMAT_SLACK_MRKDWN)

    assert "<b>" not in text and "&lt;b&gt;&amp;s" in text
    assert f" ↕ <{_url('x(1)')}|dropped at 13:00>, <{_url('y)2')}|spiked at 14:00>" in text


def test_plain_has_no_markup_and_keeps_the_url_line() -> None:
    text = _render_digest(_hostile_pair(), ALERT_MESSAGE_FORMAT_PLAIN)

    assert (
        f"▼ 13:00 {_HOSTILE} 0 vs 520.8 (100.0%) ↕ dropped at 13:00, spiked at 14:00\n"
        f"  details: {_url('x(1)')}"
    ) in text


# ── templates a user saved ────────────────────────────────────────────────


@pytest.mark.parametrize("message_format", _ALL_FORMATS)
def test_a_saved_custom_item_template_renders_exactly_as_before(message_format: str) -> None:
    """Nothing is appended to a template the user wrote: the time and the
    timeline appear only where a template asks for them."""
    template = "${scope_name}: ${actual_count}/${expected_count}"

    text = _render_digest(_windy_items(), message_format, items_template=template)

    assert "↕" not in text
    assert "13:00" not in text.split("\n", 2)[2]
    assert "custom" in text and "0/520" in text.replace("\\", "")


def test_a_custom_template_can_use_the_new_variables() -> None:
    template = "${bucket_label} ${scope_name}${scope_timeline}"
    validate_template_configuration(
        destination_type="slack",
        message_format=ALERT_MESSAGE_FORMAT_PLAIN,
        message_template=None,
        items_template=template,
    )

    text = _render_digest(_windy_items(), ALERT_MESSAGE_FORMAT_PLAIN, items_template=template)

    assert (
        "Nov 26 13:00 custom_price_middle_choose ↕ dropped at Nov 26 13:00, spiked at 14:00"
    ) in text


def test_the_new_variables_are_newline_free_and_documented() -> None:
    assert "bucket_label" in ALERT_ITEM_TEMPLATE_VARIABLES
    assert "scope_timeline" in ALERT_ITEM_TEMPLATE_VARIABLES
    for fmt in _ALL_FORMATS:
        template = get_digest_items_template(fmt)
        # The digest line names its span, which is ``${bucket_label}`` for a
        # one-bucket incident; ``${bucket_label}`` stays documented for the
        # custom templates that still say it.
        assert "${span_label}" in template and "${scope_timeline}" in template
        assert "${peak_label}" in template and "${episodes_label}" in template
    for name in ("span_label", "peak_label", "episodes_label"):
        assert name in ALERT_ITEM_TEMPLATE_VARIABLES


def test_the_rule_preview_resolves_the_new_variables() -> None:
    """A template the validator accepts must not print "${bucket_label}" back."""
    firing = SimulatedRuleFiring(
        anomaly_id=uuid.uuid4(),
        scope_type="event",
        scope_ref="r",
        scope_name="checkout",
        event_type_id=None,
        event_id=None,
        bucket=datetime(2026, 11, 26, 9, tzinfo=UTC),
        direction="drop",
        actual_count=1,
        expected_count=2,
        absolute_delta=-1,
        percent_delta=50.0,
    )

    rendered = render_firing_item(
        firing,
        message_format=ALERT_MESSAGE_FORMAT_PLAIN,
        items_template="${bucket_label} ${scope_name}[${scope_timeline}]",
    )

    assert rendered == "09:00 checkout[]"


# ── the AI note's context ─────────────────────────────────────────────────


def test_a_drop_to_zero_then_a_spike_of_similar_size_is_a_possible_catch_up() -> None:
    """middle: 520.8 missing, then 470.6 extra an hour later. high: 83.3
    missing, then 362.8 extra — four times as much, so not called one."""
    pairs = find_catch_ups(_windy_items())

    assert [(p.drop.scope_name, p.spike.scope_name) for p in pairs] == [
        ("custom_price_middle_choose", "custom_price_middle_choose")
    ]


def test_a_spike_before_the_drop_or_a_partial_drop_is_not_a_catch_up() -> None:
    hour = lambda h: datetime(2026, 11, 26, h, tzinfo=UTC)  # noqa: E731
    spike_first = [
        _item("a", "spike", 200, 100, bucket=hour(9)),
        _item("a", "drop", 0, 100, bucket=hour(10)),
    ]
    half_drop = [
        _item("b", "drop", 50, 100, bucket=hour(9)),
        _item("b", "spike", 150, 100, bucket=hour(10)),
    ]

    assert find_catch_ups(spike_first) == []
    assert find_catch_ups(half_drop) == []


def test_many_unrelated_scopes_spiking_in_one_bucket_are_found() -> None:
    (shared,) = find_shared_spikes(_windy_items())

    assert shared.bucket == datetime(2026, 11, 26, 11, tzinfo=UTC)
    assert len(shared.items) == 7
    # Two spiking scopes are not "many".
    two = [i for i in _windy_items() if i.scope_name.startswith("custom_price")]
    assert find_shared_spikes(two) == []


def _capture_prompt(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    captured: dict[str, str] = {}

    def fake_complete(system_prompt: str, user_prompt: str, **kwargs: object) -> str:
        captured["user_prompt"] = user_prompt
        return "explained"

    monkeypatch.setattr("tripl.services.llm_service.is_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr("tripl.services.llm_service.complete", fake_complete)
    return captured


def test_the_ai_prompt_carries_both_patterns_in_the_project_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _capture_prompt(monkeypatch)
    delivery = _fixtures(_windy_items(), ALERT_MESSAGE_FORMAT_SLACK_MRKDWN)["delivery"]

    am._build_ai_explanation(
        delivery,
        scan_name="Snowplow Events (iOS)",
        project_name="windy-ios",
        item_context_cache={},
        project_timezone=_MOSCOW,
    )

    prompt = captured["user_prompt"]
    assert "Times are in Europe/Moscow." in prompt
    assert "bucket 2026-11-26 13:00" in prompt
    assert (
        "- possible late delivery or backfill: custom_price_middle_choose fell to 0 "
        "against 520.8 expected at 2026-11-26 13:00, then came in 470.6 above expected "
        "at 2026-11-26 14:00, close to the 520.8 that went missing"
    ) in prompt
    assert "custom_price_high_choose fell to" not in prompt
    assert (
        "- 7 different events spiked in the same bucket, 2026-11-26 14:00, "
        "shortly after other scopes fell to near zero: "
    ) in prompt
    assert "often means the data arrived late" in prompt
    assert "often means delayed data landing at once" in prompt
    assert "Offer late data as a possibility, not a finding" in prompt
    assert "Do not name a release, platform, time or cause" in prompt


def test_the_ai_prompt_claims_no_pattern_the_items_do_not_show(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _capture_prompt(monkeypatch)
    items = [
        _item("checkout", "drop", 40, 100, bucket=datetime(2026, 11, 26, 9, tzinfo=UTC)),
        _item("login", "spike", 300, 100, bucket=datetime(2026, 11, 26, 10, tzinfo=UTC)),
    ]

    am._build_ai_explanation(
        _fixtures(items, ALERT_MESSAGE_FORMAT_PLAIN)["delivery"],
        scan_name="s",
        project_name="p",
        item_context_cache={},
    )

    prompt = captured["user_prompt"]
    assert "Patterns across this window" not in prompt
    assert "arrived late" not in prompt
    # No zone given: the times are UTC and the prompt says so.
    assert "Times are in UTC." in prompt
    assert "bucket 2026-11-26 09:00" in prompt


# ── what is NOT late data ─────────────────────────────────────────────────


def test_one_surge_seen_at_three_levels_is_not_three_scopes_spiking() -> None:
    """A surge in one event also lifts its event type and the project total.
    Those three nest; they are one surge, not three scopes agreeing."""
    hour = datetime(2026, 11, 26, 11, tzinfo=UTC)
    items = [
        _item("all", "spike", 1300, 1000, bucket=hour, scope_type="project_total"),
        _item("purchase_type", "spike", 400, 100, bucket=hour, scope_type="event_type"),
        _item("purchase", "spike", 400, 100, bucket=hour),
    ]

    assert find_shared_spikes(items) == []


def test_small_rises_do_not_make_a_shared_spike() -> None:
    hour = datetime(2026, 11, 26, 11, tzinfo=UTC)
    items = [_item(name, "spike", 120, 100, bucket=hour) for name in ("a", "b", "c")]

    assert find_shared_spikes(items) == []


def test_a_shared_spike_with_no_drop_before_it_is_not_called_late_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three events up 60% in one morning hour is also what a campaign looks
    like. The prompt lists it, and tells the model not to call it late data."""
    captured = _capture_prompt(monkeypatch)
    hour = datetime(2026, 11, 26, 6, tzinfo=UTC)
    items = [
        _item(name, "spike", 160, 100, bucket=hour) for name in ("open_app", "view_map", "search")
    ]

    am._build_ai_explanation(
        _fixtures(items, ALERT_MESSAGE_FORMAT_PLAIN)["delivery"],
        scan_name="s",
        project_name="p",
        item_context_cache={},
        project_timezone=_MOSCOW,
    )

    prompt = captured["user_prompt"]
    assert "- 3 different events spiked in the same bucket, 2026-11-26 09:00: " in prompt
    assert "shortly after" not in prompt
    assert "do not call it late data on this alone" in prompt
    assert "often means" not in prompt
    assert "Say that" not in prompt


def test_a_catch_up_must_follow_the_drop_within_hours() -> None:
    items = [
        _item("a", "drop", 0, 300, bucket=datetime(2026, 11, 26, 1, tzinfo=UTC)),
        _item("a", "spike", 700, 400, bucket=datetime(2026, 11, 27, 9, tzinfo=UTC)),
    ]

    assert find_catch_ups(items) == []


def test_a_catch_up_needs_more_than_a_handful_of_missing_events() -> None:
    """0 vs 3 at night, then 8 vs 4 an hour later, passes the ratio by chance."""
    items = [
        _item("a", "drop", 0, 3, bucket=datetime(2026, 11, 26, 1, tzinfo=UTC)),
        _item("a", "spike", 8, 4, bucket=datetime(2026, 11, 26, 2, tzinfo=UTC)),
    ]

    assert find_catch_ups(items) == []


# ── edges of the clock ────────────────────────────────────────────────────


def test_a_digest_of_daily_buckets_names_their_utc_day_in_the_window() -> None:
    """West of Greenwich the bucket's midnight is the evening before; the
    window must name the day the line does."""
    daily = _item("revenue", "drop", 10, 100, bucket=datetime(2026, 11, 26, tzinfo=UTC))

    lines = _render_digest(
        [daily],
        ALERT_MESSAGE_FORMAT_PLAIN,
        timezone="America/Los_Angeles",
        bucket_intervals={daily.id: "1d"},
    ).splitlines()

    assert lines[1] == "Nov 26 UTC"
    assert "▼ Nov 26 revenue 10 vs 100 (90.0%)" in lines


def test_the_hour_the_clocks_go_back_is_told_apart_by_its_offset() -> None:
    """02:00 happens twice in Berlin on Oct 25; without the offset the timeline
    read "dropped at 02:00, spiked at 02:00"."""
    items = [
        _item("a", "drop", 0, 100, bucket=datetime(2026, 10, 25, 0, tzinfo=UTC)),
        _item("a", "spike", 200, 100, bucket=datetime(2026, 10, 25, 1, tzinfo=UTC)),
    ]

    lines = _render_digest(items, ALERT_MESSAGE_FORMAT_PLAIN, timezone="Europe/Berlin").splitlines()

    assert lines[1] == "Oct 25, 02:00 UTC+2–02:00 UTC+1 Europe/Berlin"
    assert (
        "▼ 02:00 UTC+2 a 0 vs 100 (100.0%) ↕ dropped at 02:00 UTC+2, spiked at 02:00 UTC+1" in lines
    )
    # An ordinary hour carries no offset.
    assert bucket_clock(items, "Europe/Berlin").label(datetime(2026, 10, 25, 3, tzinfo=UTC)) == (
        "04:00"
    )


def test_drift_lines_in_a_digest_carry_their_time_too() -> None:
    drift = _item("ev", "spike", 1, 1, bucket=datetime(2026, 11, 26, 9, tzinfo=UTC))
    drift.scope_type = "property_drift"

    text = _render_digest([drift], ALERT_MESSAGE_FORMAT_PLAIN)

    assert any(line.startswith("◆ 12:00 ") for line in text.splitlines())


def test_a_scope_with_many_incidents_shows_each_line_its_own() -> None:
    """Past four incidents the timeline is cut, but never so that a line's own
    incident is the one left out."""
    items = [
        _item(
            "a",
            "drop" if hour % 2 else "spike",
            0 if hour % 2 else 200,
            100,
            bucket=datetime(2026, 11, 26, hour, tzinfo=UTC),
            incident=f"i{hour}",
        )
        for hour in range(3, 9)
    ]
    last = items[-1]

    text = am._build_items_text(
        [last],
        message_format=ALERT_MESSAGE_FORMAT_PLAIN,
        items_template=None,
        digest=True,
        clock=bucket_clock(items, "UTC"),
        timeline_items=items,
    )

    assert (
        "↕ +2 earlier, dropped at 05:00, spiked at 06:00, dropped at 07:00, spiked at 08:00" in text
    )
    first = am._build_items_text(
        [items[0]],
        message_format=ALERT_MESSAGE_FORMAT_PLAIN,
        items_template=None,
        digest=True,
        clock=bucket_clock(items, "UTC"),
        timeline_items=items,
    )
    assert (
        "↕ dropped at 03:00, spiked at 04:00, dropped at 05:00, spiked at 06:00, +2 more" in first
    )
