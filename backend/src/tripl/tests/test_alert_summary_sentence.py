"""``${summary_sentence}``: one plain-English sentence per alert item.

The reader of an alert is often an analyst who did not set the rule up. The
default immediate item now leads with a sentence that says what happened, when,
and whose event it is, before the numbers line the rule's author reads.
"""

from __future__ import annotations

import contextlib
import uuid
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.orm import Session, sessionmaker

from tripl.alert_templates import (
    ALERT_ITEM_TEMPLATE_VARIABLES,
    ALERT_MESSAGE_FORMAT_PLAIN,
    ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
    DEFAULT_ALERT_ITEMS_TEMPLATES,
    DEFAULT_DRIFT_ALERT_ITEMS_TEMPLATES,
    DriftLineFacts,
    SummaryFacts,
    get_digest_items_template,
    summary_sentence,
)
from tripl.alert_timeline import BucketClock
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.domain_enums import MetricScopeType
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.event_type_owner import EventTypeOwner
from tripl.models.organization import DEFAULT_ORG_ID, OrganizationMember
from tripl.models.project import Project
from tripl.models.project_member import ProjectMember
from tripl.models.scan_config import ScanConfig
from tripl.models.user import User
from tripl.services.alerting.alert_owner_routing import OwnerContact
from tripl.services.alerting.alerting_rendering import build_items_text
from tripl.tests._alert_messages import _assert_strict_markdownv2
from tripl.worker.tasks import alerts_messages as am

_ALL_FORMATS = (
    ALERT_MESSAGE_FORMAT_PLAIN,
    ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
)
_WHEN = "between 14:00 and 15:00"


def _sentence(
    scope_type: str,
    *,
    name: str = "checkout_open",
    direction: str = "drop",
    actual: float = 600,
    expected: float = 1000,
    percent: float = 40,
    unit: str | None = None,
    owners: tuple[str, ...] = (),
    when: str = _WHEN,
    **drift: Any,
) -> str:
    return summary_sentence(
        SummaryFacts(
            drift=DriftLineFacts(
                scope_type=scope_type,
                expected_count=expected,
                percent_delta=percent,
                **drift,
            ),
            scope_name=name,
            direction=direction,
            actual_count=actual,
            metric_unit=unit,
            when=when,
            owners=owners,
        )
    )


# ── one sentence per kind of finding ──────────────────────────────────────


def test_a_drop_says_how_much_less_often_and_when() -> None:
    assert _sentence(MetricScopeType.event.value, owners=("Ann",)) == (
        "checkout_open arrived 40% less often than usual between 14:00 and 15:00 (owner: Ann)."
    )


def test_a_rise_says_how_much_more_often() -> None:
    assert _sentence(MetricScopeType.event.value, direction="spike", actual=1400, percent=40) == (
        "checkout_open arrived 40% more often than usual between 14:00 and 15:00."
    )


def test_a_rise_past_doubling_says_times() -> None:
    assert _sentence(
        MetricScopeType.event.value, direction="spike", actual=2000, percent=100
    ).startswith("checkout_open arrived twice as often as usual")
    assert _sentence(
        MetricScopeType.event.value, direction="spike", actual=3500, percent=250
    ).startswith("checkout_open arrived 3.5 times as often as usual")


def test_an_event_that_stopped_says_so_and_what_was_usual() -> None:
    assert _sentence(MetricScopeType.event.value, actual=0, percent=100) == (
        "checkout_open did not arrive at all between 14:00 and 15:00, against a usual 1000."
    )


def test_no_baseline_yet_does_not_invent_a_percentage() -> None:
    text = _sentence(MetricScopeType.event.value, actual=12, expected=0, percent=0)
    assert text == (
        "checkout_open arrived 12 times between 14:00 and 15:00, "
        "with no baseline yet to compare against."
    )
    assert "%" not in text


def test_an_event_type_and_the_project_total_name_their_subject() -> None:
    assert _sentence(MetricScopeType.event_type.value, name="checkout").startswith(
        "Events of type checkout arrived 40% less often"
    )
    assert _sentence(MetricScopeType.project_total.value, name="All events").startswith(
        "All events arrived 40% less often"
    )


def test_a_percent_metric_speaks_in_points() -> None:
    text = _sentence(
        MetricScopeType.metric.value,
        name="checkout_conversion",
        actual=0.042,
        expected=0.061,
        percent=31.1,
        unit="%",
    )
    assert text.startswith("checkout_conversion was 4.2% against a usual 6.1%")
    assert text.endswith(", 1.9 points lower.")
    assert "31" not in text


def test_a_count_metric_says_its_change_and_its_values() -> None:
    text = _sentence(
        MetricScopeType.metric.value,
        name="orders",
        direction="spike",
        actual=1300,
        expected=1000,
        percent=30,
    )
    assert text == "orders was 30% higher than usual between 14:00 and 15:00 (1300 against 1000)."


def test_a_release_regression_names_both_versions() -> None:
    text = _sentence(
        MetricScopeType.release_regression.value,
        name="checkout_open",
        percent=52,
        drift_type="volume_drop",
        drift_field="2.4.0",
        sample_value="2.3.9",
    )
    assert text == "checkout_open arrived 52% less often in 2.4.0 than in 2.3.9."
    missing = _sentence(
        MetricScopeType.release_regression.value,
        drift_type="missing",
        drift_field="2.4.0",
        sample_value="2.3.9",
    )
    assert missing == "checkout_open stopped arriving in 2.4.0; 2.3.9 still sends it."


@pytest.mark.parametrize(
    ("scope_type", "drift", "expected"),
    [
        (
            MetricScopeType.schema.value,
            {"drift_type": "type_changed", "drift_field": "amount"},
            "checkout_open changed type in the warehouse.",
        ),
        (
            MetricScopeType.distribution.value,
            {"drift_type": "distribution_shift", "drift_field": "platform"},
            "The mix of values in checkout_open shifted from usual.",
        ),
        (
            MetricScopeType.variable_value_drift.value,
            {"drift_field": "tier", "sample_value": "platinum"},
            "Property ${tier} received values the tracking plan does not list: platinum.",
        ),
        (
            MetricScopeType.property_drift.value,
            {"drift_type": "missing_required", "drift_field": "plan"},
            "checkout_open is missing a property the tracking plan requires (${plan}).",
        ),
    ],
)
def test_a_drift_says_what_changed_shape_without_counts(
    scope_type: str, drift: dict[str, str], expected: str
) -> None:
    assert _sentence(scope_type, **drift) == expected


def test_every_sentence_is_one_sentence() -> None:
    for scope_type in MetricScopeType:
        text = _sentence(scope_type.value)
        assert text.endswith(".") and not text.endswith(".."), (scope_type, text)
        assert "\n" not in text, scope_type


# ── owners ────────────────────────────────────────────────────────────────


def test_two_owners_are_named_and_the_rest_counted() -> None:
    assert _sentence(MetricScopeType.event.value, owners=("Ann", "Bo")).endswith(
        "(owners: Ann and Bo)."
    )
    assert _sentence(MetricScopeType.event.value, owners=("Ann", "Bo", "Cy", "Di")).endswith(
        "(owners: Ann, Bo and 2 more)."
    )
    assert "owner" not in _sentence(MetricScopeType.event.value)


# ── the bucket as a clause ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("interval", "expected"),
    [
        ("1h", "between 14:00 and 15:00"),
        ("1d", "on Nov 26"),
        ("1w", "in the week of Nov 26"),
        (None, "at 14:00"),
    ],
)
def test_span_label_per_interval(interval: str | None, expected: str) -> None:
    clock = BucketClock(zone=ZoneInfo("UTC"), with_date=False)
    assert clock.span_label(datetime(2026, 11, 26, 14, tzinfo=UTC), interval) == expected


def test_span_label_without_a_bucket_is_empty() -> None:
    clock = BucketClock(zone=ZoneInfo("UTC"), with_date=False)
    assert clock.span_label(None, "1h") == ""


# ── the templates ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("message_format", _ALL_FORMATS)
def test_the_immediate_defaults_lead_with_the_sentence(message_format: str) -> None:
    for defaults in (DEFAULT_ALERT_ITEMS_TEMPLATES, DEFAULT_DRIFT_ALERT_ITEMS_TEMPLATES):
        first_line = defaults[message_format].split("\n", 1)[0]
        assert first_line.endswith("- ${summary_sentence}")


@pytest.mark.parametrize("message_format", _ALL_FORMATS)
def test_the_digest_defaults_do_not_carry_the_sentence(message_format: str) -> None:
    for scope_type in (None, MetricScopeType.event.value, MetricScopeType.schema.value):
        assert "summary_sentence" not in get_digest_items_template(message_format, scope_type)


def test_the_variable_is_listed_for_saved_templates() -> None:
    assert "summary_sentence" in ALERT_ITEM_TEMPLATE_VARIABLES


# ── the send ──────────────────────────────────────────────────────────────


def test_a_near_total_drop_never_reads_as_nothing_arrived() -> None:
    assert _sentence(MetricScopeType.event.value, actual=2, percent=99.8) == (
        "checkout_open arrived 99% less often than usual between 14:00 and 15:00."
    )


@pytest.mark.parametrize(
    ("scope_type", "drift", "expected"),
    [
        (
            MetricScopeType.source_freshness.value,
            {
                "drift_type": "source_late",
                "drift_field": "Production events",
                "sample_value": "newest event 7h ago (expected within 3h)",
            },
            "Data for Production events is late.",
        ),
        (
            MetricScopeType.lifecycle.value,
            {
                "drift_type": "sunset_overdue",
                "drift_field": "signup",
                "sample_value": "signup still receives 1,240/day, sunset 2026-09-01",
            },
            "signup is past its sunset date and still arrives.",
        ),
    ],
)
def test_a_status_item_does_not_print_its_line_twice(
    scope_type: str, drift: dict[str, str], expected: str
) -> None:
    assert _sentence(scope_type, **drift) == expected
    item = _item(
        "Production events",
        scope_type=scope_type,
        event_id=None,
        expected_count=0.0,
        **drift,
    )
    text = build_items_text([item], message_format=ALERT_MESSAGE_FORMAT_PLAIN, items_template=None)
    assert text.startswith(f"- {expected}\n")
    assert text.count(drift["sample_value"]) == 1


_HOSTILE = "a_b*c[d](e)~f`g>h#i+j-k=l|m{n}o.p!q\\r<b>&s"


def _item(name: str = "checkout_open", **overrides: Any) -> AlertDeliveryItem:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "delivery_id": uuid.uuid4(),
        "scope_type": MetricScopeType.event.value,
        "scope_ref": str(uuid.uuid4()),
        "scope_name": name,
        "event_id": uuid.uuid4(),
        "bucket": datetime(2026, 11, 26, 14, tzinfo=UTC),
        "direction": "drop",
        "actual_count": 600.0,
        "expected_count": 1000.0,
        "absolute_delta": 400.0,
        "percent_delta": 40.0,
        "details_path": None,
        "monitoring_path": None,
    }
    values.update(overrides)
    return AlertDeliveryItem(**values)


class _NoQuerySession:
    """A session that refuses every statement: the owner lookup is patched."""

    no_autoflush = contextlib.nullcontext()

    def execute(self, *_args: object, **_kwargs: object) -> object:
        raise AssertionError("no query expected")


@pytest.fixture
def owner_lookups(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []

    def fake_resolve(_session: object, _project_id: uuid.UUID, scopes: list[object]):
        calls.append(len(scopes))
        return [
            [
                OwnerContact(
                    user_id=uuid.uuid4(),
                    name=_HOSTILE,
                    owned=("event_type", uuid.uuid4()),
                )
            ]
            for _ in scopes
        ]

    monkeypatch.setattr(am, "resolve_owners_sync", fake_resolve)
    monkeypatch.setattr(am, "_event_owner_names", lambda *_args: {})
    monkeypatch.setattr(am, "build_alert_item_context", lambda *_args, **_kwargs: ("", ""))
    monkeypatch.setattr(am, "attribution_line_for_scope", lambda *_args, **_kwargs: "")
    return calls


def _send_text(
    items: list[AlertDeliveryItem],
    message_format: str,
    *,
    items_template: str | None = None,
    digest: bool = False,
) -> str:
    delivery = AlertDelivery(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        scan_config_id=uuid.uuid4(),
        matched_count=len(items),
        payload_snapshot={"digest": digest},
    )
    delivery.items = items
    request = am.build_render_request(
        _NoQuerySession(),  # type: ignore[arg-type]
        delivery,
        destination=AlertDestination(id=uuid.uuid4(), type="webhook", name="hook"),
        rule=AlertRule(
            id=uuid.uuid4(),
            name="rule",
            message_format=message_format,
            message_template="${items_text}",
            items_template=items_template,
        ),
        scan_config=ScanConfig(id=delivery.scan_config_id, name="scan", interval="1h"),
        project=None,
    )
    return am._render_delivery_message(request, request.message_format)


def test_the_send_names_the_owner_and_the_hour(owner_lookups: list[int]) -> None:
    text = _send_text([_item()], ALERT_MESSAGE_FORMAT_PLAIN)
    assert text.startswith(
        "- checkout_open arrived 40% less often than usual between 14:00 and 15:00 (owner: "
    )


def test_owners_are_looked_up_once_per_delivery(owner_lookups: list[int]) -> None:
    items = [_item(f"checkout_open_{index}") for index in range(8)]
    _send_text(items, ALERT_MESSAGE_FORMAT_PLAIN)
    assert owner_lookups == [8]


def test_a_digest_looks_owners_up_only_for_a_template_with_the_sentence(
    owner_lookups: list[int],
) -> None:
    _send_text([_item()], ALERT_MESSAGE_FORMAT_PLAIN, digest=True)
    assert owner_lookups == []
    _send_text(
        [_item()],
        ALERT_MESSAGE_FORMAT_PLAIN,
        items_template="${summary_sentence}",
        digest=True,
    )
    assert owner_lookups == [1]


def test_a_saved_template_renders_unchanged_and_looks_nobody_up(
    owner_lookups: list[int],
) -> None:
    saved = "${scope_name}: ${direction_label} ${actual_count}"
    text = _send_text([_item()], ALERT_MESSAGE_FORMAT_PLAIN, items_template=saved)
    assert text == "checkout_open: down 600"
    assert owner_lookups == []


@pytest.mark.parametrize("message_format", _ALL_FORMATS)
def test_the_sentence_is_escaped_for_its_format(
    message_format: str, owner_lookups: list[int]
) -> None:
    text = _send_text([_item(_HOSTILE)], message_format)
    sentence = text.split("\n", 1)[0]
    if message_format == ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2:
        _assert_strict_markdownv2(text)
    elif message_format in (ALERT_MESSAGE_FORMAT_TELEGRAM_HTML, ALERT_MESSAGE_FORMAT_SLACK_MRKDWN):
        assert "<b>" not in sentence and "&lt;b&gt;" in sentence
    else:
        assert f"- {_HOSTILE} arrived" in sentence


# ── the simulator preview ─────────────────────────────────────────────────


def test_the_preview_fills_the_sentence() -> None:
    from tripl.tests._alert_messages import _pair, _previewed

    _item_row, firing = _pair(
        scope_type=MetricScopeType.event.value,
        scope_name="checkout_open",
        actual_count=1400,
        expected_count=1000,
        absolute_delta=400,
        percent_delta=40,
    )
    previewed = _previewed(
        firing, message_format=ALERT_MESSAGE_FORMAT_PLAIN, items_template="${summary_sentence}"
    )
    assert previewed.startswith("checkout_open arrived 40% more often than usual")
    assert "owner" not in previewed


# ── owners from real rows ─────────────────────────────────────────────────


def test_the_send_names_the_events_own_owner_else_its_types(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Through the real lookup: the Owner set on the event (the Events page
    column) wins; an event without one, or whose owner left the project,
    names its type's owners."""
    with sync_session_factory() as session:
        project = Project(id=uuid.uuid4(), name="Shop", slug="shop")
        event_type = EventType(
            id=uuid.uuid4(), project_id=project.id, name="page", display_name="Page"
        )
        session.add(project)
        session.flush()
        session.add(event_type)
        session.flush()

        def user(name: str, *, member: bool) -> uuid.UUID:
            row = User(
                id=uuid.uuid4(),
                email=f"{name.lower()}@example.com",
                name=name,
                password_hash="x",
            )
            session.add(row)
            session.flush()
            if member:
                session.add(
                    OrganizationMember(
                        organization_id=DEFAULT_ORG_ID, user_id=row.id, role="member"
                    )
                )
                session.add(ProjectMember(project_id=project.id, user_id=row.id, role="editor"))
            return row.id

        ann = user("Ann", member=True)
        bob = user("Bob", member=True)
        gone = user("Gone", member=False)
        session.add(EventTypeOwner(event_type_id=event_type.id, user_id=ann))
        events = {
            name: Event(
                id=uuid.uuid4(),
                project_id=project.id,
                event_type_id=event_type.id,
                name=name,
                owner_id=owner,
            )
            for name, owner in (("owned", bob), ("unowned", None), ("left", gone))
        }
        session.add_all(events.values())
        session.commit()

        items = [
            _item(name, event_id=None, scope_ref=str(event.id)) for name, event in events.items()
        ]
        text = build_items_text(
            items,
            message_format=ALERT_MESSAGE_FORMAT_PLAIN,
            items_template="${summary_sentence}",
            facts=am.load_item_facts(
                session,
                items,
                scan_config_id=uuid.uuid4(),
                scan_interval="1h",
                owners_project_id=project.id,
            ),
        )
    owned, unowned, left = text.split("\n")
    assert owned.endswith("(owner: Bob).")
    assert unowned.endswith("(owner: Ann).")
    assert left.endswith("(owner: Ann).")
