"""Test on a destination whose stored secret cannot be decrypted says so, not 500."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from cryptography.fernet import Fernet
from httpx import AsyncClient
from sqlalchemy import update

from tripl import crypto
from tripl.config import settings
from tripl.models.alert_destination import AlertDestination
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_draft_destination_send_test import _capture_posts, _destination, _project

_DESTINATIONS: dict[str, tuple[dict[str, object], str]] = {
    "slack": (
        {"webhook_url": "https://hooks.slack.com/services/T000/B000/XXX"},
        "webhook_url_encrypted",
    ),
    "telegram": ({"bot_token": "123:abc", "chat_id": "-1001"}, "bot_token_encrypted"),
    "webhook": ({"target_url": "https://93.184.216.34/hook"}, "target_url_encrypted"),
}


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # Without a key the cipher passes any text through, so nothing is unreadable.
    monkeypatch.setattr(settings, "encryption_key", Fernet.generate_key().decode())
    crypto.reset_cipher_cache()
    yield
    crypto.reset_cipher_cache()


@pytest.mark.parametrize("draft", [False, True], ids=["saved", "edit draft"])
@pytest.mark.parametrize("kind", _DESTINATIONS)
async def test_an_unreadable_secret_is_a_config_error(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, kind: str, draft: bool
) -> None:
    posted = _capture_posts(monkeypatch)
    slug = f"unreadable-{kind}-{int(draft)}"
    await _project(client, slug)
    settings, column = _DESTINATIONS[kind]
    form = {"type": kind, "name": "Ops", "enabled": True, **settings}
    destination_id = await _destination(client, slug, form)
    async with TestSessionLocal() as session, session.begin():
        await session.execute(
            update(AlertDestination)
            .where(AlertDestination.id == uuid.UUID(destination_id))
            .values({column: "not-a-ciphertext"})
        )

    base = f"/api/v1/projects/{slug}/alert-destinations"
    if draft:
        # The dialog cannot show a secret, so it sends the form without one.
        body = {"destination_id": destination_id, "type": kind, "name": "Ops"}
        if "chat_id" in settings:
            body["chat_id"] = str(settings["chat_id"])
        resp = await client.post(f"{base}/test", json=body)
    else:
        resp = await client.post(f"{base}/{destination_id}/test")

    assert resp.status_code == 200, resp.text
    answer = resp.json()
    assert (answer["ok"], answer["error_kind"], answer["sent_at"]) == (False, "config", None)
    assert "Enter it again" in answer["error"]
    assert posted == []
