"""How one alert item reads: values, links, sparkline and top movers."""

import uuid
from datetime import UTC, datetime

from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.tests._alert_world import _metric_scope_delivery_item


def test_release_regression_item_renders_readable_release_line() -> None:
    from tripl.alert_templates import get_default_items_template, render_alert_template
    from tripl.models.alert_delivery_item import AlertDeliveryItem
    from tripl.services.alerting.alerting_rendering import build_item_template_context

    item = AlertDeliveryItem(
        id=uuid.uuid4(),
        delivery_id=uuid.uuid4(),
        scope_type="release_regression",
        scope_ref=str(uuid.uuid4()),
        scope_name="Login",
        event_id=uuid.uuid4(),
        event_type_id=None,
        bucket=datetime(2026, 5, 1, 12, tzinfo=UTC),
        direction="drop",
        actual_count=0,
        expected_count=200,
        absolute_delta=200,
        percent_delta=100.0,
        drift_type="missing",
        drift_field="2.1.0",
        sample_value="2.0.0",
    )
    context = build_item_template_context(item, message_format="plain")
    rendered = render_alert_template(get_default_items_template("plain"), context)
    assert "Release regression Login" in rendered
    # "vs 2.0.0", not "(was 2.0.0)": the line now continues into the basis
    # clause, and a parenthetical mid-sentence read as an aside. What the
    # clause says, and why, is asserted in
    # test_release_regression_alert_link.py.
    assert "release: disappeared in 2.1.0 vs 2.0.0" in rendered
    assert "actual=0" in rendered
    assert "expected=200 (adoption-adjusted)" in rendered


def test_an_event_item_does_not_offer_the_same_link_twice() -> None:
    """`details` and `monitoring` resolve to one page for an event scope.

    `/events/detail/<id>` redirects to `/monitoring/event/<id>`, and that view
    carries the field values, meta fields AND the charts — so both builders
    produce the same URL and printing it under two labels advertised a choice
    that does not exist.
    """
    from tripl.alert_templates import get_default_items_template, render_alert_template
    from tripl.models.alert_delivery_item import AlertDeliveryItem
    from tripl.services.alerting.alerting_rendering import build_item_template_context

    event_id = uuid.uuid4()
    same = f"https://tripl.example/p/demo/monitoring/event/{event_id}"
    item = AlertDeliveryItem(
        id=uuid.uuid4(),
        delivery_id=uuid.uuid4(),
        scope_type="event",
        scope_ref=str(event_id),
        scope_name="Login",
        event_id=event_id,
        event_type_id=None,
        bucket=datetime(2026, 5, 1, 12, tzinfo=UTC),
        direction="drop",
        actual_count=10,
        expected_count=100,
        absolute_delta=90,
        percent_delta=90.0,
        details_path=same,
        monitoring_path=same,
    )
    rendered = render_alert_template(
        get_default_items_template("plain"),
        build_item_template_context(item, message_format="plain"),
    )
    assert rendered.count(same) == 1, rendered
    assert "monitoring:" not in rendered


def test_a_scope_whose_two_links_differ_still_offers_both() -> None:
    """An event-type row points at the event type AND at the underlying event,
    which are different pages, so collapsing must not reach that case."""
    from tripl.alert_templates import get_default_items_template, render_alert_template
    from tripl.models.alert_delivery_item import AlertDeliveryItem
    from tripl.services.alerting.alerting_rendering import build_item_template_context

    event_id, type_id = uuid.uuid4(), uuid.uuid4()
    details = f"https://tripl.example/p/demo/monitoring/event/{event_id}"
    monitoring = f"https://tripl.example/p/demo/monitoring/event-type/{type_id}"
    item = AlertDeliveryItem(
        id=uuid.uuid4(),
        delivery_id=uuid.uuid4(),
        scope_type="event_type",
        scope_ref=str(type_id),
        scope_name="Purchases",
        event_id=event_id,
        event_type_id=type_id,
        bucket=datetime(2026, 5, 1, 12, tzinfo=UTC),
        direction="drop",
        actual_count=10,
        expected_count=100,
        absolute_delta=90,
        percent_delta=90.0,
        details_path=details,
        monitoring_path=monitoring,
    )
    rendered = render_alert_template(
        get_default_items_template("plain"),
        build_item_template_context(item, message_format="plain"),
    )
    assert details in rendered
    assert monitoring in rendered


def test_format_metric_alert_value_percent_rules() -> None:
    from tripl.alert_templates import format_metric_alert_value

    # Percent metrics store fractions: scale ×100, integral drops the decimal.
    assert format_metric_alert_value(0.08, "%") == "8%"
    assert format_metric_alert_value(0.083, "%") == "8.3%"
    assert format_metric_alert_value(1.0, "%") == "100%"
    assert format_metric_alert_value(0.0, "%") == "0%"
    # Binary float noise must not force a decimal: 0.08 - 0.04 != exact 0.04.
    assert format_metric_alert_value(0.08 - 0.04, "%") == "4%"
    # Any other unit passes through unchanged for the shared stringifier.
    assert format_metric_alert_value(0.08, None) == 0.08
    assert format_metric_alert_value(0.08, "ms") == 0.08
    assert format_metric_alert_value(12.0, "users") == 12.0


def test_metric_scope_percent_item_renders_scaled_values() -> None:
    from tripl.alert_templates import get_default_items_template, render_alert_template
    from tripl.services.alerting.alerting_rendering import ItemFacts, build_item_template_context

    item = _metric_scope_delivery_item(actual=0.08, expected=0.04, delta=0.04)
    context = build_item_template_context(
        item, message_format="plain", facts=ItemFacts(metric_unit="%")
    )
    rendered = render_alert_template(get_default_items_template("plain"), context)
    assert "actual=8%" in rendered
    assert "expected=4%" in rendered
    assert "delta=4% (100.0%)" in rendered

    fractional = _metric_scope_delivery_item(actual=0.083, expected=0.04, delta=0.043)
    context = build_item_template_context(
        fractional, message_format="plain", facts=ItemFacts(metric_unit="%")
    )
    rendered = render_alert_template(get_default_items_template("plain"), context)
    assert "actual=8.3%" in rendered
    assert "delta=4.3% (100.0%)" in rendered


def test_metric_scope_non_percent_and_event_items_render_unchanged() -> None:
    """Regression: only unit='%' opts in — other units and scopes stay raw."""
    from tripl.alert_templates import get_default_items_template, render_alert_template
    from tripl.services.alerting.alerting_rendering import ItemFacts, build_item_template_context

    template = get_default_items_template("plain")
    item = _metric_scope_delivery_item(actual=12.0, expected=4.0, delta=8.0)
    for unit in (None, "users", "ms"):
        rendered = render_alert_template(
            template,
            build_item_template_context(
                item, message_format="plain", facts=ItemFacts(metric_unit=unit)
            ),
        )
        assert "actual=12" in rendered
        assert "expected=4," in rendered
        assert "delta=8 (100.0%)" in rendered

    event_item = AlertDeliveryItem(
        id=uuid.uuid4(),
        delivery_id=uuid.uuid4(),
        scope_type="event",
        scope_ref=str(uuid.uuid4()),
        scope_name="Login",
        event_id=uuid.uuid4(),
        event_type_id=None,
        bucket=datetime(2026, 5, 1, 12, tzinfo=UTC),
        direction="spike",
        actual_count=200,
        expected_count=20.5,
        absolute_delta=179.5,
        percent_delta=875.6,
    )
    rendered = render_alert_template(
        template,
        build_item_template_context(event_item, message_format="plain"),
    )
    assert "actual=200" in rendered
    assert "expected=20.5" in rendered
    assert "delta=179.5 (875.6%)" in rendered


def test_build_sparkline_handles_empty_flat_and_varied_inputs() -> None:
    from tripl.anomaly_context import build_sparkline

    assert build_sparkline([]) == ""

    # All-identical → mid block, length preserved.
    flat = build_sparkline([5, 5, 5, 5])
    assert len(flat) == 4
    assert flat == flat[0] * 4

    # Ascending series → strictly non-decreasing block heights.
    ascending = build_sparkline([1, 2, 3, 4, 5, 6, 7, 8])
    blocks = "▁▂▃▄▅▆▇█"
    assert ascending[0] == blocks[0]
    assert ascending[-1] == blocks[-1]
    levels = [blocks.index(ch) for ch in ascending]
    assert levels == sorted(levels)

    # Width cap: trim to last N when input longer.
    long_series = list(range(40))
    capped = build_sparkline(long_series, width=10)
    assert len(capped) == 10


def test_format_top_movers_renders_signed_percent_and_truncates_value() -> None:
    from types import SimpleNamespace

    from tripl.anomaly_context import format_top_movers

    movers = [
        SimpleNamespace(
            breakdown_column="country",
            breakdown_value="RU",
            actual_count=42,
            expected_count=10.0,
        ),
        SimpleNamespace(
            breakdown_column="device",
            breakdown_value="extremely-long-device-identifier-string",
            actual_count=2,
            expected_count=10.0,
        ),
        # Zero baseline → "+inf%" label so we never divide by zero.
        SimpleNamespace(
            breakdown_column="referrer",
            breakdown_value="new_one",
            actual_count=5,
            expected_count=0.0,
        ),
    ]
    rendered = format_top_movers(movers)  # type: ignore[arg-type]
    # Country: (42-10)/10*100 = +320%
    assert "country=RU +320%" in rendered
    # Device value truncated with ellipsis at MAX_MOVER_VALUE_LEN-1 chars.
    assert "device=extremely-long-device-i…" in rendered
    # Zero baseline labeled +inf%.
    assert "referrer=new_one +inf%" in rendered
    # Separator: middle dot with spaces.
    assert rendered.count(" · ") == 2
