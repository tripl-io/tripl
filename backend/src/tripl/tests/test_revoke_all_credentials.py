"""A password reset and an account takeover end the same credentials.

Every session, password reset link and API key minted before either stops
working. What differs is the link itself: the redeemed reset link stays as a
used row, and only a takeover drops a pending address verification.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from tripl.auth_utils import hash_password, verify_password
from tripl.models.api_key import ApiKey
from tripl.models.email_verification_token import EmailVerificationToken
from tripl.models.password_reset_token import PasswordResetToken
from tripl.models.user import User
from tripl.models.user_session import UserSession
from tripl.services.accounts import api_key_service, auth_service, email_verification_service
from tripl.services.oidc.accounts import reclaim
from tripl.tests.conftest import TestSessionLocal

OLD_PASSWORD = "Password123!"
NEW_PASSWORD = "Another-Password456!"
REVOKED_BEFORE = datetime(2026, 1, 1, tzinfo=UTC)


async def _account_with_credentials(email: str) -> uuid.UUID:
    async with TestSessionLocal() as session:
        user = User(
            id=uuid.uuid4(), email=email, name="U", password_hash=hash_password(OLD_PASSWORD)
        )
        session.add(user)
        await session.commit()
        await auth_service.create_session_for_user(session, user.id)
        for name in ("live", "revoked"):
            key, _token = await api_key_service.create_key(
                session, user.id, name=name, scope="read", expires_in_days=None
            )
            if name == "revoked":
                key.revoked_at = REVOKED_BEFORE
        await email_verification_service.issue_token(session, user)
        await session.commit()
        return user.id


async def _reset(email: str) -> None:
    async with TestSessionLocal() as session:
        issued = await auth_service.request_password_reset(session, email)
        assert issued is not None
        user, raw_token = issued
        session.add(
            PasswordResetToken(
                user_id=user.id,
                token_hash="sibling",
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
        await session.commit()
        await auth_service.confirm_password_reset(session, raw_token, NEW_PASSWORD)


async def _take_over(email: str) -> None:
    async with TestSessionLocal() as session:
        issued = await auth_service.request_password_reset(session, email)
        assert issued is not None
        user, _raw_token = issued
        await reclaim(session, user, datetime.now(UTC))
        await session.commit()


@pytest.mark.parametrize("how", ["reset", "takeover"])
async def test_every_credential_of_the_account_ends(how: str) -> None:
    email = f"{how}@example.com"
    user_id = await _account_with_credentials(email)
    bystander_id = await _account_with_credentials("bystander@example.com")

    await (_reset if how == "reset" else _take_over)(email)

    async with TestSessionLocal() as session:
        user = await session.get(User, user_id)
        assert user is not None
        assert user.credential_epoch == 1
        assert not verify_password(OLD_PASSWORD, user.password_hash)
        assert verify_password(NEW_PASSWORD, user.password_hash) is (how == "reset")

        async def _rows(model: type, owner: uuid.UUID) -> list:  # type: ignore[type-arg]
            return list((await session.scalars(select(model).where(model.user_id == owner))).all())

        assert await _rows(UserSession, user_id) == []
        keys = {key.name: key for key in await _rows(ApiKey, user_id)}
        assert keys["live"].revoked_at is not None
        assert keys["revoked"].revoked_at.replace(tzinfo=UTC) == REVOKED_BEFORE

        reset_tokens = await _rows(PasswordResetToken, user_id)
        pending_verifications = await _rows(EmailVerificationToken, user_id)
        if how == "reset":
            assert [token.used_at is not None for token in reset_tokens] == [True]
            assert len(pending_verifications) == 1
        else:
            assert reset_tokens == []
            assert pending_verifications == []

        assert len(await _rows(UserSession, bystander_id)) == 1
        assert [k.revoked_at is None for k in await _rows(ApiKey, bystander_id)].count(True) == 1
