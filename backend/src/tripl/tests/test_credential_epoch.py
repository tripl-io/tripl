"""Stale-epoch sessions and API keys are rejected after takeover or password reset.

``reclaim()`` and ``confirm_password_reset()`` lock the user row and remove
existing credentials, but a concurrent request that already authenticated before
the takeover/reset committed could still mint a new session or API key after
the commit. ``credential_epoch`` closes that race on every read path.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from tripl.config import settings
from tripl.main import app
from tripl.models.api_key import ApiKey
from tripl.models.user import User
from tripl.models.user_session import UserSession
from tripl.services.accounts import api_key_service, auth_service
from tripl.services.oidc.accounts import reclaim
from tripl.tests.conftest import TestSessionLocal

PASSWORD = "Password123!"
NEW_PASSWORD = "Another-Password456!"


def _new_client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _register(email: str) -> uuid.UUID:
    async with _new_client() as client:
        resp = await client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": PASSWORD, "name": "Epoch User"},
        )
        assert resp.status_code == 201, resp.text
        return uuid.UUID(resp.json()["id"])


async def _reset_password(email: str) -> None:
    async with TestSessionLocal() as session:
        issued = await auth_service.request_password_reset(session, email)
        assert issued is not None
        _user, raw_token = issued
        await auth_service.confirm_password_reset(session, raw_token, NEW_PASSWORD)


async def test_api_key_minted_with_pre_reclaim_session_epoch_is_rejected() -> None:
    user_id = await _register("reclaim-epoch@example.com")

    async with TestSessionLocal() as session:
        user = await session.get(User, user_id)
        assert user is not None
        assert user.credential_epoch == 0
        await reclaim(session, user, datetime.now(UTC))
        await session.commit()

    # Simulates a request authenticated at epoch 0 finishing create_key after reclaim().
    async with TestSessionLocal() as session:
        stale_key, stale_token = await api_key_service.create_key(
            session,
            user_id,
            name="stale",
            scope="read",
            expires_in_days=None,
            credential_epoch=0,
        )
        fresh_key, fresh_token = await api_key_service.create_key(
            session,
            user_id,
            name="fresh",
            scope="read",
            expires_in_days=None,
        )
        assert stale_key.credential_epoch == 0
        assert fresh_key.credential_epoch == 1
        assert await api_key_service.verify_and_touch(session, stale_token) is None
        assert await api_key_service.verify_and_touch(session, fresh_token) is not None

    assert (
        await auth_service.credential_still_live(TestSessionLocal, api_key_id=stale_key.id) is False
    )
    assert (
        await auth_service.credential_still_live(TestSessionLocal, api_key_id=fresh_key.id) is True
    )

    async with _new_client() as client:
        stale_resp = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {stale_token}"}
        )
        assert stale_resp.status_code == 401
        fresh_resp = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {fresh_token}"}
        )
        assert fresh_resp.status_code == 200


async def test_session_minted_with_stale_epoch_after_password_reset_is_rejected() -> None:
    email = "reset-epoch@example.com"
    user_id = await _register(email)
    await _reset_password(email)

    async with TestSessionLocal() as session:
        user = await session.get(User, user_id)
        assert user is not None
        assert user.credential_epoch == 1
        stale_token = await auth_service.create_session_for_user(session, user_id)
        stale_row = await session.scalar(select(UserSession).where(UserSession.user_id == user_id))
        assert stale_row is not None
        stale_row.credential_epoch = 0
        stale_session_id = stale_row.id
        await session.commit()

    stale_live = await auth_service.credential_still_live(
        TestSessionLocal, user_session_id=stale_session_id
    )
    assert stale_live is False

    async with _new_client() as client:
        client.cookies.set(settings.session_cookie_name, stale_token)
        resp = await client.get("/api/v1/auth/me")
        assert resp.status_code == 401

    async with TestSessionLocal() as session:
        assert await session.get(UserSession, stale_session_id) is None

    async with _new_client() as client:
        login = await client.post(
            "/api/v1/auth/login", json={"email": email, "password": NEW_PASSWORD}
        )
        assert login.status_code == 200, login.text
        me = await client.get("/api/v1/auth/me")
        assert me.status_code == 200


async def test_http_api_key_creation_inherits_session_epoch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    email = "inherit-epoch@example.com"
    user_id = await _register(email)
    await _reset_password(email)

    real_create_key = api_key_service.create_key

    async def _create_key_after_takeover(*args: Any, **kwargs: Any) -> Any:
        # Simulate reclaim() committing after authentication read the epoch-1
        # session, right before create_key() persists the new API key.
        async with TestSessionLocal() as other_session:
            other_user = await other_session.get(User, user_id)
            assert other_user is not None
            await reclaim(other_session, other_user, datetime.now(UTC))
            await other_session.commit()
        return await real_create_key(*args, **kwargs)

    monkeypatch.setattr(api_key_service, "create_key", _create_key_after_takeover)

    async with _new_client() as client:
        login = await client.post(
            "/api/v1/auth/login", json={"email": email, "password": NEW_PASSWORD}
        )
        assert login.status_code == 200, login.text
        created = await client.post(
            "/api/v1/me/api-keys", json={"name": "epoch-key", "scope": "read"}
        )
        assert created.status_code == 201, created.text
        key_id = uuid.UUID(created.json()["id"])
        token = created.json()["token"]

    async with TestSessionLocal() as session:
        user = await session.get(User, user_id)
        key = await session.get(ApiKey, key_id)
        assert user is not None
        assert key is not None
        assert user.credential_epoch == 2
        assert key.credential_epoch == 1

    async with _new_client() as client:
        me = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me.status_code == 401
