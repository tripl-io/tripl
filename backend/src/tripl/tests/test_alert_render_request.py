"""One request behind every text of a delivery: message, parts, fallback and AI note."""

from __future__ import annotations

import contextlib
import re
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from tripl.alert_templates import (
    ALERT_MESSAGE_FORMAT_PLAIN,
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
    DEFAULT_ALERT_ITEMS_TEMPLATES,
    DEFAULT_DRIFT_ALERT_ITEMS_TEMPLATES,
    DIRECTIONLESS_SCOPES,
    build_drift_line,
    drift_statement,
)
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.domain_enums import MetricScopeType
from tripl.models.scan_config import ScanConfig
from tripl.services.alerting.alerting_rendering import ItemFacts, drift_facts
from tripl.tests._render_requests import render_request
from tripl.worker.tasks import alerts_messages as am

_BUCKET = datetime(2026, 11, 26, 14, tzinfo=UTC)
_FACTS = ItemFacts(
    sparkline="▁▅█",
    top_movers="platform=ios",
    attribution="most of it comes from ios",
    owners=("Ann",),
    bucket_interval="1h",
)
_ALL_FORMATS = tuple(DEFAULT_ALERT_ITEMS_TEMPLATES)
_STATEMENT_SCOPES = sorted(
    DIRECTIONLESS_SCOPES | {MetricScopeType.source_freshness.value, MetricScopeType.lifecycle.value}
)


def _item(name: str = "checkout", **overrides: Any) -> AlertDeliveryItem:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "scope_type": "event",
        "scope_ref": str(uuid.uuid4()),
        "scope_name": name,
        "bucket": _BUCKET,
        "direction": "drop",
        "actual_count": 60.0,
        "expected_count": 100.0,
        "absolute_delta": 40.0,
        "percent_delta": 40.0,
    }
    return AlertDeliveryItem(**{**values, **overrides})


def _delivery(items: list[AlertDeliveryItem], *, digest: bool = False) -> AlertDelivery:
    delivery = AlertDelivery(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        scan_config_id=uuid.uuid4(),
        matched_count=len(items),
        payload_snapshot={"digest": digest},
    )
    delivery.items = items
    return delivery


@pytest.fixture
def prompts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    captured: list[str] = []

    def fake_complete(_system: str, user_prompt: str, **_kwargs: object) -> str:
        captured.append(user_prompt)
        return "explained"

    monkeypatch.setattr("tripl.services.ai.llm_service.complete", fake_complete)
    return captured


@pytest.mark.parametrize("digest", [False, True])
def test_the_ai_note_reads_the_facts_the_message_prints(
    digest: bool, prompts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        am, "build_alert_item_context", lambda *_a, **_k: (_FACTS.sparkline, _FACTS.top_movers)
    )
    monkeypatch.setattr(am, "attribution_line_for_scope", lambda *_a, **_k: _FACTS.attribution)
    monkeypatch.setattr(am, "_resolve_item_owners", lambda *_a: {})
    delivery = _delivery([_item()], digest=digest)
    request = am.build_render_request(
        SimpleNamespace(no_autoflush=contextlib.nullcontext()),  # type: ignore[arg-type]
        delivery,
        destination=AlertDestination(id=uuid.uuid4(), type="slack", name="#a"),
        rule=AlertRule(id=uuid.uuid4(), name="rule"),
        scan_config=ScanConfig(id=delivery.scan_config_id, name="scan", interval="1h"),
        project=None,
    )

    assert request.digest is digest
    assert am._build_ai_explanation(request) == "explained"
    for fact in (_FACTS.sparkline, _FACTS.top_movers, _FACTS.attribution):
        assert fact in prompts[0]


@pytest.mark.parametrize("scope_type", _STATEMENT_SCOPES)
def test_the_ai_note_reads_the_statement_the_drift_line_prints(
    scope_type: str, prompts: list[str]
) -> None:
    item = _item(
        "checkout.tier",
        scope_type=scope_type,
        drift_type="new_property",
        drift_field="tier",
        sample_value="gold, platinum",
    )
    statement = drift_statement(drift_facts(item))
    assert statement and build_drift_line(drift_facts(item)).endswith(statement)

    am._build_ai_explanation(render_request(_delivery([item])))

    (line,) = [line for line in prompts[0].splitlines() if line.startswith("- [")]
    assert line.count(statement) == 1
    # Its counts are not a volume move, so the model never sees them as one.
    assert "actual" not in line
    assert "value drift: " not in line and "] drift: " not in line


@pytest.mark.parametrize("message_format", _ALL_FORMATS)
def test_every_format_renders_the_same_facts(message_format: str) -> None:
    item = _item()
    request = render_request(_delivery([item]), facts={item.id: _FACTS})

    text = re.sub(r"\\(.)", r"\1", am._render_delivery_message(request, message_format))

    assert "between 14:00 and 15:00 (owner: Ann)." in text
    assert "why: most of it comes from ios" in text
    assert "movers: platform=ios" in text
    assert "trend: ▁▅█" in text


@pytest.mark.parametrize("message_format", _ALL_FORMATS)
@pytest.mark.parametrize("digest", [False, True])
def test_a_message_carrying_part_of_a_delivery(digest: bool, message_format: str) -> None:
    """A digest's header describes the whole of it on every message; the count
    of any other message is its own."""
    items = [_item(f"event{n}", bucket=_BUCKET + timedelta(hours=n)) for n in range(4)]
    request = render_request(_delivery(items, digest=digest), digest=digest)

    text = re.sub(
        r"\\(.)", r"\1", am._render_delivery_message(request, message_format, items=items[3:])
    )

    assert ("4 alerts" if digest else "1 alerts") in text.splitlines()[0]
    assert ("14:00–17:00" in text) is digest
    assert "event3" in text
    assert "event0" not in "\n".join(text.splitlines()[1:])


@pytest.mark.parametrize("digest", [False, True])
def test_the_ai_note_is_inside_a_digest_and_after_any_other_message(digest: bool) -> None:
    request = render_request(_delivery([_item()], digest=digest), digest=digest)
    text = am._render_delivery_message(
        request, ALERT_MESSAGE_FORMAT_PLAIN, ai_explanation="It broke."
    )
    assert text.count("It broke.") == 1
    assert (text.index("It broke.") < text.rindex("checkout")) is digest


@pytest.mark.parametrize(
    "templates", [DEFAULT_ALERT_ITEMS_TEMPLATES, DEFAULT_DRIFT_ALERT_ITEMS_TEMPLATES]
)
def test_the_default_items_differ_between_formats_only_by_escaping(
    templates: dict[str, str],
) -> None:
    plain = templates[ALERT_MESSAGE_FORMAT_PLAIN]
    assert plain.startswith("- ${summary_sentence}\n  ${scope_label} ${scope_name}")
    escaped = templates[ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2]
    assert escaped.startswith("\\- ")
    assert {re.sub(r"\\(.)", r"\1", template) for template in templates.values()} == {plain}
