"""The plain-text fallback keeps the AI note on the first message it delivers."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from tripl.alert_templates import (
    ALERT_MESSAGE_FORMAT_PLAIN,
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
    DIGEST_ALERT_MESSAGE_TEMPLATES,
)
from tripl.models import Base
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_rule import AlertRule
from tripl.tests.test_alerting import _seed_telegram_length_case
from tripl.worker.tasks import alerts

_NOTE = "Checkout fell across the whole window."


@pytest.mark.parametrize("digest", [True, False])
@pytest.mark.parametrize(
    "message_format",
    [ALERT_MESSAGE_FORMAT_TELEGRAM_HTML, ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2],
)
def test_a_split_fallback_still_carries_the_note_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, message_format: str, digest: bool
) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'fallback_note.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    delivery_id, _names = _seed_telegram_length_case(
        factory,
        item_count=60,
        message_template=DIGEST_ALERT_MESSAGE_TEMPLATES[ALERT_MESSAGE_FORMAT_PLAIN],
        ai_explanation_enabled=True,
    )
    with factory() as session:
        delivery = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert delivery is not None
        delivery.payload_snapshot = {"digest": True} if digest else {}
        rule = session.get(AlertRule, delivery.rule_id)
        assert rule is not None
        rule.message_format = message_format
        session.commit()

    posts: list[str] = []

    def post(url: str, body: dict[str, object], headers: object = None) -> None:
        if body.get("parse_mode"):
            raise ValueError("Bad Request: can't parse entities")
        posts.append(str(body["text"]))

    monkeypatch.setattr(alerts, "_get_sync_session", factory)
    monkeypatch.setattr(alerts, "_post_json", post)
    monkeypatch.setattr(alerts, "_build_ai_explanation", lambda *_a, **_k: _NOTE)

    result = alerts.send_alert_delivery.run(delivery_id)

    assert result["status"] == "sent", result
    assert len(posts) > 1
    assert _NOTE in posts[0]
    assert sum(post_text.count(_NOTE) for post_text in posts) == 1
    engine.dispose()
