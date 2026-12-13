"""A provider-verified sign-in takes over an account nobody proved the address of.

Self-hosted, every account is verified at creation, so being verified says
nothing about who reads the address: anyone could sign up with someone else's
address before its owner first signs in with Google. ``users.email_proven_at``
records actual proof (a provider sign-in, a confirmed verification link, a
mailed password reset), and the first provider sign-in for an address never
proven takes the account over clean. Google itself is never reached, as in
``test_google_sign_in``.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import select

from tripl.auth_utils import hash_password, verify_password
from tripl.config import settings
from tripl.main import app
from tripl.models.api_key import ApiKey
from tripl.models.organization import DEFAULT_ORG_ID
from tripl.models.user import User
from tripl.models.user_session import UserSession
from tripl.services import (
    auth_service,
    email_verification_service,
    google_login_service,
    instance_login,
)
from tripl.services.oidc import idp_http
from tripl.services.oidc.id_tokens import IdTokenClaims
from tripl.tests._tenancy import use_multi_tenant
from tripl.tests.conftest import TestSessionLocal

START = "/api/v1/auth/google/start"
CALLBACK = "/api/v1/auth/google/callback"
DISCOVERY = idp_http.Discovery(
    issuer=google_login_service.GOOGLE_ISSUER,
    authorization_endpoint="https://accounts.google.com/o/oauth2/v2/auth",
    token_endpoint="https://oauth2.googleapis.com/token",
    jwks_uri="https://www.googleapis.com/oauth2/v3/certs",
    token_endpoint_auth_methods=("client_secret_post",),
    id_token_signing_algs=("RS256",),
)
OWNER_OF_ADDRESS = IdTokenClaims(
    issuer=google_login_service.GOOGLE_ISSUER,
    subject="g-1",
    email="victim@gmail.com",
    email_verified=True,
    name="Victim",
)
PASSWORD = "Password123!"
NEW_PASSWORD = "Another-Password456!"


class Google:
    """Who Google vouches for in the next callback."""

    def __init__(self) -> None:
        self.claims = OWNER_OF_ADDRESS

    def authenticate(self, **_kwargs: object) -> IdTokenClaims:
        return self.claims


@pytest.fixture(autouse=True)
def google(monkeypatch: pytest.MonkeyPatch) -> Google:
    monkeypatch.setattr(settings, "google_client_id", "client-1")
    monkeypatch.setattr(settings, "google_client_secret", "secret-1")
    monkeypatch.setattr(idp_http, "fetch_discovery", lambda _issuer: DISCOVERY)
    fake = Google()
    monkeypatch.setattr(google_login_service, "_authenticate", fake.authenticate)
    return fake


def _new_client() -> AsyncClient:
    """A client with its own cookie jar, sharing the app and DB."""
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _sign_in(client: AsyncClient) -> Response:
    client.cookies.clear()
    started = await client.get(START, params={"next": "/projects"})
    assert started.status_code == 302, started.text
    query = parse_qs(urlparse(started.headers["location"]).query)
    resp = await client.get(CALLBACK, params={"code": "c-1", "state": query["state"][0]})
    assert resp.status_code == 302, resp.text
    assert resp.headers["location"] == "http://test/projects"
    return resp


async def _register(email: str) -> uuid.UUID:
    """A self-hosted password sign-up of ``email``, by whoever typed it."""
    async with _new_client() as other:
        resp = await other.post(
            "/api/v1/auth/register",
            json={"email": email, "password": PASSWORD, "name": "Someone"},
        )
        assert resp.status_code == 201, resp.text
        return uuid.UUID(resp.json()["id"])


async def _user_id(email: str) -> uuid.UUID:
    async with TestSessionLocal() as session:
        user_id: uuid.UUID | None = await session.scalar(select(User.id).where(User.email == email))
        assert user_id is not None
        return user_id


async def _account(user_id: uuid.UUID) -> User:
    async with TestSessionLocal() as session:
        user = await session.get(User, user_id)
        assert user is not None
        return user


async def _give_api_key(user_id: uuid.UUID) -> uuid.UUID:
    key_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(
            ApiKey(
                id=key_id,
                user_id=user_id,
                organization_id=DEFAULT_ORG_ID,
                name="cli",
                key_prefix=f"tk_w_{key_id.hex[:6]}",
                key_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                scope="write",
            )
        )
        await session.commit()
    return key_id


async def _key_revoked(key_id: uuid.UUID) -> bool:
    async with TestSessionLocal() as session:
        key = await session.get(ApiKey, key_id)
        assert key is not None
        return key.revoked_at is not None


async def _sessions_of(user_id: uuid.UUID) -> set[uuid.UUID]:
    async with TestSessionLocal() as session:
        return set(
            await session.scalars(select(UserSession.id).where(UserSession.user_id == user_id))
        )


async def _assert_taken_over(user_id: uuid.UUID, *, password: str, key_id: uuid.UUID) -> None:
    account = await _account(user_id)
    assert not verify_password(password, account.password_hash)
    assert await _key_revoked(key_id)
    assert account.email_proven_at is not None


async def _assert_left_alone(user_id: uuid.UUID, *, password: str, key_id: uuid.UUID) -> None:
    account = await _account(user_id)
    assert verify_password(password, account.password_hash)
    assert not await _key_revoked(key_id)
    assert account.email_proven_at is not None


async def test_a_self_registered_account_is_taken_over_by_the_owner_of_the_address(
    client: AsyncClient,
) -> None:
    """``client`` registered test@example.com first; the squatter is a plain member."""
    user_id = await _register("victim@gmail.com")
    registered = await _account(user_id)
    assert registered.email_verified_at is not None
    assert registered.email_proven_at is None
    key_id = await _give_api_key(user_id)
    squatter_sessions = await _sessions_of(user_id)
    assert squatter_sessions

    await _sign_in(client)

    me = await client.get("/api/v1/auth/me")
    assert me.status_code == 200, me.text
    assert me.json()["email"] == "victim@gmail.com"
    await _assert_taken_over(user_id, password=PASSWORD, key_id=key_id)
    remaining = await _sessions_of(user_id)
    assert remaining
    assert not remaining & squatter_sessions

    # Proven now: the next provider sign-in keeps what the owner set up since.
    later_key = await _give_api_key(user_id)
    await _sign_in(client)
    assert not await _key_revoked(later_key)


async def test_an_address_proven_by_a_mailed_reset_is_left_alone(client: AsyncClient) -> None:
    user_id = await _register("victim@gmail.com")
    async with TestSessionLocal() as session:
        issued = await auth_service.request_password_reset(session, "victim@gmail.com")
        assert issued is not None
        raw_token = issued[1]
    async with TestSessionLocal() as session:
        await auth_service.confirm_password_reset(session, raw_token, NEW_PASSWORD)
    assert (await _account(user_id)).email_proven_at is not None
    key_id = await _give_api_key(user_id)

    await _sign_in(client)

    await _assert_left_alone(user_id, password=NEW_PASSWORD, key_id=key_id)


async def test_an_address_proven_by_a_verification_link_is_left_alone(
    client: AsyncClient,
) -> None:
    user_id = await _register("victim@gmail.com")
    async with TestSessionLocal() as session:
        user = await session.get(User, user_id)
        assert user is not None
        raw_token = await email_verification_service.issue_token(session, user)
        await session.commit()
    async with TestSessionLocal() as session:
        user = await session.get(User, user_id)
        assert user is not None
        await email_verification_service.confirm(
            session, raw_token, session_user=user, session_token_hash="not-a-session"
        )
    key_id = await _give_api_key(user_id)

    await _sign_in(client)

    await _assert_left_alone(user_id, password=PASSWORD, key_id=key_id)


async def test_a_reset_link_an_owner_handed_over_proves_nothing(client: AsyncClient) -> None:
    owner_id = await _user_id("test@example.com")
    user_id = await _register("victim@gmail.com")
    async with TestSessionLocal() as session:
        raw_token, _expires_at = await session.run_sync(
            auth_service.stage_password_reset_token, user_id, issued_by_id=owner_id
        )
        await session.commit()
    async with TestSessionLocal() as session:
        await auth_service.confirm_password_reset(session, raw_token, NEW_PASSWORD)
    reset = await _account(user_id)
    assert verify_password(NEW_PASSWORD, reset.password_hash)
    assert reset.email_proven_at is None
    key_id = await _give_api_key(user_id)

    await _sign_in(client)

    await _assert_taken_over(user_id, password=NEW_PASSWORD, key_id=key_id)


async def test_an_account_redeemed_from_an_invitation_is_taken_over(
    client: AsyncClient,
) -> None:
    """The inviter receives the raw link, so redeeming it proves nothing."""
    minted = await client.post(
        "/api/v1/users/invitations", json={"email": "victim@gmail.com", "role": "member"}
    )
    assert minted.status_code == 201, minted.text
    token = minted.json()["accept_path"].rsplit("/", 1)[-1]
    async with _new_client() as invitee:
        accepted = await invitee.post(
            f"/api/v1/auth/invitations/{token}/accept",
            json={"password": PASSWORD, "name": "Invited"},
        )
        assert accepted.status_code == 201, accepted.text
    user_id = await _user_id("victim@gmail.com")
    redeemed = await _account(user_id)
    assert redeemed.email_verified_at is not None
    assert redeemed.email_proven_at is None
    key_id = await _give_api_key(user_id)

    await _sign_in(client)

    await _assert_taken_over(user_id, password=PASSWORD, key_id=key_id)


async def test_an_account_verified_before_the_upgrade_is_left_alone(
    client: AsyncClient,
) -> None:
    """The migration counts every account verified at upgrade time as proven."""
    user_id = await _register("victim@gmail.com")
    async with TestSessionLocal() as session:
        user = await session.get(User, user_id)
        assert user is not None
        user.email_proven_at = user.email_verified_at
        await session.commit()
    key_id = await _give_api_key(user_id)

    await _sign_in(client)

    await _assert_left_alone(user_id, password=PASSWORD, key_id=key_id)


async def test_a_platform_admin_is_never_taken_over(client: AsyncClient, google: Google) -> None:
    """``client`` registered test@example.com, the first account: a platform admin."""
    admin_id = await _user_id("test@example.com")
    admin = await _account(admin_id)
    assert admin.is_platform_admin
    assert admin.email_proven_at is None
    key_id = await _give_api_key(admin_id)
    google.claims = replace(OWNER_OF_ADDRESS, email="test@example.com")

    await _sign_in(client)

    await _assert_left_alone(admin_id, password=PASSWORD, key_id=key_id)


@pytest.mark.parametrize(("verified", "taken_over"), [(True, False), (False, True)])
async def test_hosted_still_goes_by_verification(
    monkeypatch: pytest.MonkeyPatch, verified: bool, taken_over: bool
) -> None:
    """Hosted, only proof verifies an account, so a verified one is never taken over."""
    use_multi_tenant(monkeypatch)
    user_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(
            User(
                id=user_id,
                email="victim@gmail.com",
                name="Someone",
                password_hash=hash_password(PASSWORD),
                email_verified_at=datetime.now(UTC) if verified else None,
            )
        )
        await session.commit()
    key_id = await _give_api_key(user_id)

    async with TestSessionLocal() as session:
        await instance_login.sign_in_verified(
            google_login_service.provider(), session, email="victim@gmail.com", name=None
        )
        await session.commit()

    account = await _account(user_id)
    assert verify_password(PASSWORD, account.password_hash) is not taken_over
    assert await _key_revoked(key_id) is taken_over
    assert account.email_verified_at is not None
