"""What a release-regression alert links to, and what its line claims.

The trigger was a real alert:

    - Release regression spot:open:wind: down, actual=345, expected=715.7,
      delta=370.7 (51.8%)
      release: dropped in 15.7.5 (was 15.7.4)
      details: https://tripl.example.com/p/acme-ios/monitoring/event/c36b3ba...

Two defects, both the product's fault:

(a) The link opened the event's monitoring page, which charts the event across
    ALL versions over the chart's own range against the seasonal baseline. The
    alert's numbers come from one release's cohort over the activation-anchored
    rollout-overlap window. Different numerator, denominator, window and
    estimator — the page could not corroborate the alert even in principle.
    Every alert item links to its incident instead.

(b) The line never said what it measured, so ``expected=715.7`` read as a raw
    count and the obvious reply was "so what if it's lower, the release only
    just rolled out". That objection is exactly what the normalization already
    removes.

These tests are pure: no DB, no network. The URL builders are HANDED their base
URL: ``_build_alert_audit_url`` takes a required ``app_base_url`` and reads nothing
back out of ``app_settings``, so ``BASE`` is passed to each call here the way
``dispatch._create_deliveries`` passes the value it resolved once for the whole
delivery. Nothing in this file stubs a settings read, and nothing needs to.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from tripl.alert_templates import (
    get_default_items_template,
    get_default_message_template,
    render_alert_template,
)
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.domain_enums import MetricScopeType
from tripl.worker.tasks.alerts_messages import (
    _build_item_template_context,
    telegram_message_length,
)
from tripl.worker.tasks.metrics.urls import _build_alert_audit_url

BASE = "https://tripl.example"
SLUG = "acme-ios"
# F20 PR8: every deep link names the organization; the suite runs in default.
ORG = "default"
GROUP = uuid.UUID(int=7)


def _link(delivery_id: uuid.UUID, scope_type: str, scope_ref: str) -> str:
    link = _build_alert_audit_url(
        SLUG,
        delivery_id,
        org_slug=ORG,
        app_base_url=BASE,
        scope_type=scope_type,
        scope_ref=scope_ref,
        correlation_group_id=GROUP,
    )
    assert link is not None
    return link


# The window the real alert measured over: 2026-07-24T09:00Z -> 2026-07-26T12:00Z.
WINDOW_FROM = datetime(2026, 7, 24, 9, tzinfo=UTC)
WINDOW_TO = datetime(2026, 7, 26, 12, tzinfo=UTC)


def _release_regression_item(
    *,
    event_id: uuid.UUID | None = None,
    event_type_id: uuid.UUID | None = None,
    window_from: datetime | None = WINDOW_FROM,
    actual: float = 345.0,
    expected: float = 715.7,
    kind: str = "volume_drop",
) -> AlertDeliveryItem:
    """The owner's alert, as an unsaved delivery item."""
    absolute_delta = abs(actual - expected)
    return AlertDeliveryItem(
        id=uuid.uuid4(),
        delivery_id=uuid.uuid4(),
        scope_type="release_regression",
        scope_ref=str(event_id or event_type_id or uuid.uuid4()),
        scope_name="spot:open:wind:",
        event_id=event_id,
        event_type_id=event_type_id,
        bucket=WINDOW_TO,
        direction="drop",
        actual_count=actual,
        expected_count=expected,
        absolute_delta=absolute_delta,
        percent_delta=(absolute_delta / expected * 100) if expected > 0 else 0.0,
        drift_type=kind,
        drift_field="15.7.5",
        sample_value="15.7.4",
        window_from=window_from,
    )


def _full_item(item: AlertDeliveryItem) -> AlertDeliveryItem:
    """The same item with the links it really ships with.

    ``_release_regression_item`` leaves the link NULL, so a length measured
    over it silently excludes the longest line the item has. Anything asserting
    against the 4096 ceiling has to pay for the URL.
    """
    item.details_path = _link(item.delivery_id, item.scope_type, item.scope_ref)
    return item


def _render(item: AlertDeliveryItem, message_format: str = "plain") -> str:
    return render_alert_template(
        get_default_items_template(message_format),
        _build_item_template_context(item, message_format=message_format),
    )


# --------------------------------------------------------------------------
# (a) the link
# --------------------------------------------------------------------------


@pytest.mark.parametrize("scope_type", list(MetricScopeType))
def test_every_scope_links_to_its_incident(scope_type: MetricScopeType) -> None:
    """One destination per alert, whatever fired it: the page with its actions."""
    delivery_id, scope_ref = uuid.uuid4(), str(uuid.uuid4())

    assert _link(delivery_id, scope_type.value, scope_ref) == (
        f"{BASE}/o/{ORG}/p/{SLUG}/alerting/{delivery_id}"
        f"?item={scope_type.value}:{scope_ref}&incident={GROUP}"
    )


# --------------------------------------------------------------------------
# (b) the message
# --------------------------------------------------------------------------


def test_the_expected_count_is_labelled_where_a_reader_would_misread_it() -> None:
    """The qualifier has to sit ON the number, not a line below it."""
    rendered = _render(_release_regression_item(event_id=uuid.uuid4()))
    assert "expected=715.7 (adoption-adjusted)" in rendered


def test_the_release_line_says_the_expectation_came_from_the_new_release() -> None:
    """The single fact that kills the "not everyone updated yet" misreading.

    Once the line says 715.7 was built FROM 15.7.5's own volume, low adoption
    is already priced in: a smaller cohort shrinks total_new and shrinks
    expected with it. Everything else in the line is corroboration.
    """
    rendered = _render(_release_regression_item(event_id=uuid.uuid4()))
    assert "15.7.4's share of this event at 15.7.5's own volume" in rendered
    assert "so 51.8% is share-for-share" in rendered


def test_the_release_line_names_the_window_it_measured() -> None:
    """Not the chart's 7 days: the activation-anchored rollout overlap."""
    rendered = _render(_release_regression_item(event_id=uuid.uuid4()))
    assert "over the 51h rollout overlap" in rendered


def test_the_window_clause_is_dropped_when_the_window_is_unknown() -> None:
    """Items delivered before window_from existed must still render."""
    rendered = _render(_release_regression_item(event_id=uuid.uuid4(), window_from=None))
    assert "rollout overlap" not in rendered
    # The clause that does the actual work survives.
    assert "at 15.7.5's own volume" in rendered


def test_an_event_type_scoped_regression_calls_its_scope_an_event_type() -> None:
    rendered = _render(_release_regression_item(event_type_id=uuid.uuid4()))
    assert "share of this event type at" in rendered


def test_a_zero_baseline_regression_quotes_no_ratio() -> None:
    """``expected`` 0 means there is nothing to normalize and no ratio exists.

    ``format_percent_delta`` already says "no baseline" there; printing the
    formula would present a zero as an expectation.
    """
    item = _release_regression_item(event_id=uuid.uuid4(), actual=0.0, expected=0.0, kind="missing")
    rendered = _render(item)
    assert "adoption-adjusted" not in rendered
    assert "share-for-share" not in rendered
    assert "release: disappeared in 15.7.5 vs 15.7.4" in rendered


def test_other_scopes_get_no_expected_basis_qualifier() -> None:
    """``${expected_basis}`` must be invisible everywhere else."""
    item = AlertDeliveryItem(
        id=uuid.uuid4(),
        delivery_id=uuid.uuid4(),
        scope_type="event",
        scope_ref=str(uuid.uuid4()),
        scope_name="Login",
        event_id=uuid.uuid4(),
        event_type_id=None,
        bucket=WINDOW_TO,
        direction="drop",
        actual_count=345,
        expected_count=715.7,
        absolute_delta=370.7,
        percent_delta=51.8,
        drift_type=None,
        drift_field=None,
        sample_value=None,
        window_from=None,
    )
    rendered = _render(item)
    assert "expected=715.7," in rendered
    assert "adoption-adjusted" not in rendered
    # And no unresolved placeholder leaked through.
    assert "${" not in rendered


@pytest.mark.parametrize(
    "message_format",
    ["plain", "slack_mrkdwn", "telegram_html", "telegram_markdownv2"],
)
def test_no_message_format_leaks_an_unrendered_placeholder(message_format: str) -> None:
    """A new template variable missing from one context builder prints raw."""
    rendered = _render(_release_regression_item(event_id=uuid.uuid4()), message_format)
    assert "${" not in rendered


def test_markdownv2_escapes_the_new_clauses() -> None:
    """Telegram rejects an unescaped '.', '-' or '(' in MarkdownV2."""
    rendered = _render(_release_regression_item(event_id=uuid.uuid4()), "telegram_markdownv2")
    assert "\\(adoption\\-adjusted\\)" in rendered
    assert "15\\.7\\.5" in rendered
    # Nothing double-escaped: the basis clause is escaped once, by its caller.
    assert "\\\\" not in rendered


@pytest.mark.parametrize(
    "message_format",
    ["plain", "telegram_html", "telegram_markdownv2"],
)
def test_a_full_eight_item_delivery_still_fits_one_telegram_message(
    message_format: str,
) -> None:
    """The added text is measured, not assumed.

    Telegram counts the 4096 ceiling in UTF-16 code units and dispatch chunks
    at 8 items per delivery, so the worst case that must survive is a full
    chunk of the longest item type — carrying the links it really ships with,
    in the format that escapes the most characters.

    Overshooting is survivable (``split_telegram_messages`` splits, never
    truncates), so this is a headroom guard rather than a correctness one; it
    exists because the per-item anchor is the second thing to lengthen this
    line and the next one should have to look at the number.

    The plain-English sentence that now leads every default item was the
    third, and it was looked at: a full chunk of release regressions in
    MarkdownV2 measures about 4.5k units, so it arrives as two messages. The
    guard is now that it stays a kilobyte clear of needing a third.
    """
    items = [_full_item(_release_regression_item(event_id=uuid.uuid4())) for _ in range(8)]
    items_text = "\n".join(_render(item, message_format).rstrip() for item in items)
    message = render_alert_template(
        get_default_message_template(message_format),
        _build_item_template_context(items[0], message_format=message_format),
    )
    body = message + items_text
    assert telegram_message_length(body) < 2 * 4096 - 1024


# --------------------------------------------------------------------------
# (c) WHICH item the link identifies
# --------------------------------------------------------------------------
#
# ``_build_alert_audit_url`` keyed only on ``delivery_id``, but a delivery is
# not an item: ``_delivery_chunks`` packs up to 8 items into one telegram
# delivery (``_MAX_ITEMS_PER_DELIVERY``). A rule matching 8 regressed scopes
# therefore printed 8 byte-identical "details:" lines, and clicking the sixth
# opened a row expanded over 8 siblings with nothing marking the one the
# message quoted. The alert that prompted this work carried a single item,
# which is the only reason it looked right.


def test_items_of_one_delivery_never_share_a_link() -> None:
    """``scope_ref`` alone is not an identity: a release regression's ref IS its event id."""
    delivery_id = uuid.uuid4()
    refs = [str(uuid.uuid4()) for _ in range(2)]

    links = {_link(delivery_id, scope.value, ref) for scope in MetricScopeType for ref in refs}

    assert len(links) == len(MetricScopeType) * len(refs)


def test_the_anchor_is_url_safe_for_a_scope_ref_that_is_not_a_uuid() -> None:
    """``AlertDeliveryItem.scope_ref`` is a free-form ``String(64)``."""
    scope_ref = "checkout total&spend=1#x"

    query = parse_qs(urlsplit(_link(uuid.uuid4(), "distribution", scope_ref)).query)

    assert query == {"item": [f"distribution:{scope_ref}"], "incident": [str(GROUP)]}
