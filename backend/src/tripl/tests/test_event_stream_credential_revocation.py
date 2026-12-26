"""An open project event stream ends when the credential that opened it is gone.

``GET /projects/{slug}/events/stream`` authenticates once and can stay open for
hours. Its guard re-read only project membership, so signing out, a password
reset (which deletes every session and revokes every API key), an expired
session or a revoked key left a stream opened with that credential running:
someone holding a stolen cookie or key kept receiving the project's events.
The guard now re-reads the session or key too.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from tripl.api.v1 import events_stream
from tripl.models.api_key import ApiKey
from tripl.models.user import User
from tripl.models.user_session import UserSession
from tripl.services.accounts import auth_service
from tripl.tests.conftest import TestSessionLocal

SLUG = "sse-creds"


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def _connected() -> bool:
    return False


async def _open_stream_guard(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, headers: dict[str, str] | None = None
) -> tuple[Any, _Clock]:
    """Open the stream as ``client`` and rebuild its guard on a fake clock."""
    seen: dict[str, Any] = {}
    real_guard = events_stream.membership_guard

    def spy(**kwargs: Any) -> Any:
        seen.update(kwargs)
        return real_guard(**kwargs)

    monkeypatch.setattr(events_stream, "membership_guard", spy)
    resp = await client.get(f"/api/v1/projects/{SLUG}/events/stream?max_events=0", headers=headers)
    assert resp.status_code == 200, resp.text
    monkeypatch.setattr(events_stream, "membership_guard", real_guard)

    clock = _Clock()
    bound = {
        key: value
        for key, value in seen.items()
        if key not in {"is_disconnected", "session_factory", "interval_seconds", "clock"}
    }
    guard = real_guard(
        **bound,
        is_disconnected=_connected,
        session_factory=TestSessionLocal,
        interval_seconds=1.0,
        clock=clock,
    )
    return guard, clock


@pytest.fixture
async def project(client: AsyncClient) -> None:
    resp = await client.post("/api/v1/projects", json={"name": "Creds", "slug": SLUG})
    assert resp.status_code == 201, resp.text


async def test_a_live_session_keeps_its_stream(
    client: AsyncClient, project: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    guard, clock = await _open_stream_guard(client, monkeypatch)
    for _ in range(3):
        clock.now += 1.0
        assert await guard() is False


async def test_signing_out_ends_the_stream(
    client: AsyncClient, project: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    guard, clock = await _open_stream_guard(client, monkeypatch)
    clock.now += 1.0
    assert await guard() is False

    assert (await client.post("/api/v1/auth/logout")).status_code == 204
    clock.now += 1.0
    assert await guard() is True


async def test_an_expired_session_ends_the_stream(
    client: AsyncClient, project: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    guard, clock = await _open_stream_guard(client, monkeypatch)
    async with TestSessionLocal() as session:
        await session.execute(
            update(UserSession).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()

    clock.now += 1.0
    assert await guard() is True


async def test_revoking_the_api_key_ends_the_stream(
    client: AsyncClient, project: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    issued = await client.post(
        "/api/v1/me/api-keys", json={"name": "agent", "scope": "read", "project_slug": SLUG}
    )
    assert issued.status_code == 201, issued.text
    key = issued.json()
    bearer = {"Authorization": f"Bearer {key['token']}"}
    guard, clock = await _open_stream_guard(client, monkeypatch, headers=bearer)
    clock.now += 1.0
    assert await guard() is False

    revoked = await client.delete(f"/api/v1/me/api-keys/{uuid.UUID(key['id'])}")
    assert revoked.status_code == 204, revoked.text
    clock.now += 1.0
    assert await guard() is True


async def _issue_key(client: AsyncClient) -> dict[str, str]:
    issued = await client.post(
        "/api/v1/me/api-keys", json={"name": "agent", "scope": "read", "project_slug": SLUG}
    )
    assert issued.status_code == 201, issued.text
    key: dict[str, str] = issued.json()
    return key


async def _reset_password() -> None:
    async with TestSessionLocal() as session:
        email = await session.scalar(select(User.email))
        assert email is not None
        issued = await auth_service.request_password_reset(session, email)
        assert issued is not None
        raw_token = issued[1]
    async with TestSessionLocal() as session:
        await auth_service.confirm_password_reset(session, raw_token, "Another-Password456!")


async def test_a_live_api_key_keeps_its_stream(
    client: AsyncClient, project: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = await _issue_key(client)
    bearer = {"Authorization": f"Bearer {key['token']}"}
    guard, clock = await _open_stream_guard(client, monkeypatch, headers=bearer)
    for _ in range(3):
        clock.now += 1.0
        assert await guard() is False


async def test_an_expired_api_key_ends_the_stream(
    client: AsyncClient, project: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = await _issue_key(client)
    bearer = {"Authorization": f"Bearer {key['token']}"}
    guard, clock = await _open_stream_guard(client, monkeypatch, headers=bearer)
    async with TestSessionLocal() as session:
        await session.execute(
            update(ApiKey).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()

    clock.now += 1.0
    assert await guard() is True


async def test_a_password_reset_ends_a_session_stream(
    client: AsyncClient, project: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    guard, clock = await _open_stream_guard(client, monkeypatch)
    clock.now += 1.0
    assert await guard() is False

    await _reset_password()
    clock.now += 1.0
    assert await guard() is True


async def test_a_password_reset_ends_an_api_key_stream(
    client: AsyncClient, project: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = await _issue_key(client)
    bearer = {"Authorization": f"Bearer {key['token']}"}
    guard, clock = await _open_stream_guard(client, monkeypatch, headers=bearer)
    clock.now += 1.0
    assert await guard() is False

    await _reset_password()
    clock.now += 1.0
    assert await guard() is True
