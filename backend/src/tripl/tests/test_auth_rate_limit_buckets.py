"""Separate auth buckets and the per-account sign-in throttle."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from httpx import AsyncClient
from starlette.requests import Request

from tripl import cache
from tripl.api.v1.auth import login_account_key
from tripl.config import settings
from tripl.middleware.rate_limit import (
    LOGIN_ACCOUNT_IP_RATE_LIMIT_PER_WINDOW,
    LOGIN_ACCOUNT_RATE_LIMIT_PER_WINDOW,
    RateLimitExceeded,
    TokenBucketLimiter,
    login_account_ip_rate_limiter,
    login_account_rate_limiter,
    login_rate_limiter,
    password_reset_rate_limiter,
    release_login_attempt,
    reserve_login_attempt,
    verify_email_confirm_rate_limiter,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture
def limits_on() -> Iterator[None]:
    settings.rate_limit_enabled = True
    try:
        yield
    finally:
        settings.rate_limit_enabled = False


async def _login(client: AsyncClient, email: str) -> int:
    response = await client.post("/api/v1/auth/login", json={"email": email, "password": "x"})
    return response.status_code


async def _reset_request(client: AsyncClient) -> int:
    response = await client.post(
        "/api/v1/auth/password-reset/request", json={"email": "ghost@example.com"}
    )
    return response.status_code


async def test_buckets_have_distinct_names() -> None:
    names = {
        limiter.name
        for limiter in (
            login_rate_limiter,
            password_reset_rate_limiter,
            verify_email_confirm_rate_limiter,
            login_account_rate_limiter,
            login_account_ip_rate_limiter,
        )
    }
    assert len(names) == 5


@pytest.mark.usefixtures("limits_on")
async def test_password_reset_does_not_consume_login_quota(anon_client: AsyncClient) -> None:
    statuses = [
        await _reset_request(anon_client) for _ in range(settings.rate_limit_login_per_minute + 3)
    ]
    assert statuses[-1] == 429

    # The sign-in bucket is untouched: the attempt is judged on credentials.
    assert await _login(anon_client, "ghost@example.com") == 401


@pytest.mark.usefixtures("limits_on")
async def test_login_does_not_consume_password_reset_quota(anon_client: AsyncClient) -> None:
    for _ in range(settings.rate_limit_login_per_minute + 3):
        if await _login(anon_client, "ghost@example.com") == 429:
            break
    else:
        pytest.fail("login bucket never filled")

    assert await _reset_request(anon_client) == 200


@pytest.mark.usefixtures("limits_on")
async def test_account_throttle_holds_across_addresses(anon_client: AsyncClient) -> None:
    # Fill the account-wide bucket as if the failures came from many addresses.
    for _ in range(LOGIN_ACCOUNT_RATE_LIMIT_PER_WINDOW):
        login_rate_limiter.reset()
        login_account_ip_rate_limiter.reset()
        assert await _login(anon_client, "ghost@example.com") == 401

    login_rate_limiter.reset()
    login_account_ip_rate_limiter.reset()
    blocked = await anon_client.post(
        "/api/v1/auth/login", json={"email": "ghost@example.com", "password": "x"}
    )
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) >= 1

    # The e-mail is normalised, so another spelling lands in the same bucket.
    login_rate_limiter.reset()
    assert await _login(anon_client, " Ghost@Example.com ") == 429

    # Another account is unaffected.
    login_rate_limiter.reset()
    assert await _login(anon_client, "other@example.com") == 401


@pytest.mark.usefixtures("limits_on")
async def test_one_address_is_shut_out_after_a_few_failures(anon_client: AsyncClient) -> None:
    for _ in range(LOGIN_ACCOUNT_IP_RATE_LIMIT_PER_WINDOW):
        login_rate_limiter.reset()
        assert await _login(anon_client, "ghost@example.com") == 401

    login_rate_limiter.reset()
    assert await _login(anon_client, "ghost@example.com") == 429


@pytest.mark.usefixtures("limits_on")
async def test_successful_login_is_not_charged(client: AsyncClient) -> None:
    for _ in range(LOGIN_ACCOUNT_IP_RATE_LIMIT_PER_WINDOW + 2):
        login_rate_limiter.reset()
        response = await client.post(
            "/api/v1/auth/login",
            json={"email": "test@example.com", "password": "Password123!"},
        )
        assert response.status_code == 200


def _request_from(ip: str) -> Request:
    return Request(
        {"type": "http", "method": "POST", "path": "/", "headers": [], "client": (ip, 5000)}
    )


async def test_a_released_token_is_given_back() -> None:
    limiter = TokenBucketLimiter(capacity=1, per_seconds=900.0, name="release_probe")
    limiter.acquire("k")
    with pytest.raises(RateLimitExceeded):
        limiter.acquire("k")

    limiter.refund("k")

    limiter.acquire("k")


@pytest.mark.usefixtures("limits_on")
async def test_concurrent_attempts_cannot_share_the_last_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cache, "get_async_client", lambda: None)
    account = login_account_key("ghost@example.com")
    for _ in range(LOGIN_ACCOUNT_RATE_LIMIT_PER_WINDOW - 1):
        login_account_rate_limiter.acquire(f"{login_account_rate_limiter.name}:{account}")

    # The first attempt holds the last account token while its password is
    # checked, so a second one from another address is refused meanwhile.
    assert await reserve_login_attempt(_request_from("10.0.0.1"), account) is None
    assert await reserve_login_attempt(_request_from("10.0.0.2"), account) is not None

    # A right password gives the token back.
    await release_login_attempt(_request_from("10.0.0.1"), account)
    assert await reserve_login_attempt(_request_from("10.0.0.2"), account) is None
