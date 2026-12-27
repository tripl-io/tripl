"""Token-bucket rate limiter for auth and sensitive endpoints.

Each limiter keys on client IP plus limiter name (except the failed-login
throttle, keyed on target account, and user-keyed limiters). Routes sharing a
limiter share one quota.

When ``REDIS_URL`` is set, buckets live in Redis so all workers share one
quota. Without Redis or during a Redis outage, each worker falls back to
in-memory buckets, multiplying the effective limit by worker count.
"""

from __future__ import annotations

import logging
import math
import threading
import time
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from fastapi import Request

from tripl import cache
from tripl.config import settings

logger = logging.getLogger(__name__)

# One atomic refill-and-take on a Redis hash, timed by the Redis clock so every
# worker agrees on "now". Returns the wait in seconds as a string (0 = taken);
# a string because Redis truncates a Lua number reply to an integer. With
# ARGV[4] == '1' it gives one token back instead (a reservation released).
_TAKE_TOKEN_LUA = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local capacity = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local state = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(state[1])
local ts = tonumber(state[2])
if tokens == nil or ts == nil then
  tokens = capacity
  ts = now
end
tokens = math.min(capacity, tokens + math.max(0, now - ts) * rate)
local wait = 0
if ARGV[4] == '1' then
  tokens = math.min(capacity, tokens + 1)
elseif tokens < 1 then
  wait = (1 - tokens) / rate
else
  tokens = tokens - 1
end
redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3]))
return tostring(wait)
"""


class RateLimitExceeded(Exception):
    """Raised when a caller exceeds the configured rate."""

    def __init__(self, retry_after_seconds: float) -> None:
        super().__init__(f"Rate limit exceeded; retry in {retry_after_seconds:.1f}s")
        self.retry_after_seconds = retry_after_seconds


@dataclass
class _Bucket:
    tokens: float
    updated_at: float


# Every limiter built, so :func:`reset_rate_limiters` reaches an extension's
# too. Weak: a limiter a test builds and drops goes away with it.
_LIMITERS: weakref.WeakSet[TokenBucketLimiter] = weakref.WeakSet()


class TokenBucketLimiter:
    """Refilling token bucket with burst ``capacity`` and refill window ``per_seconds``.

    ``enabled=False`` represents a 0 limit (disabled): :meth:`acquire` is a
    no-op so dependency wiring stays uniform.
    """

    def __init__(
        self, *, capacity: int, per_seconds: float, name: str, enabled: bool = True
    ) -> None:
        if capacity <= 0 or per_seconds <= 0:
            raise ValueError("capacity and per_seconds must be > 0")
        self.capacity = capacity
        self.per_seconds = per_seconds
        self.name = name
        self.enabled = enabled
        self._rate = capacity / per_seconds
        self._lock = threading.Lock()
        self._buckets: dict[str, _Bucket] = {}
        # Keep memory bounded — eviction is opportunistic on each call.
        self._max_keys = 10_000
        _LIMITERS.add(self)

    def acquire(self, key: str) -> None:
        """Consume one token for ``key``. Raises :class:`RateLimitExceeded` if empty.

        No-op when the limiter is disabled (route configured with a 0 limit).
        """
        if not self.enabled:
            return
        now = time.monotonic()
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                if len(self._buckets) >= self._max_keys:
                    self._evict_oldest_locked()
                bucket = _Bucket(tokens=self.capacity - 1, updated_at=now)
                self._buckets[key] = bucket
                return

            elapsed = now - bucket.updated_at
            bucket.tokens = min(self.capacity, bucket.tokens + elapsed * self._rate)
            bucket.updated_at = now
            if bucket.tokens < 1.0:
                deficit = 1.0 - bucket.tokens
                retry_in = deficit / self._rate
                raise RateLimitExceeded(retry_after_seconds=retry_in)
            bucket.tokens -= 1.0

    def refund(self, key: str) -> None:
        """Give back one token taken by :meth:`acquire` (never above capacity)."""
        if not self.enabled:
            return
        now = time.monotonic()
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                return
            elapsed = now - bucket.updated_at
            bucket.tokens = min(self.capacity, bucket.tokens + elapsed * self._rate + 1.0)
            bucket.updated_at = now

    def _evict_oldest_locked(self) -> None:
        oldest_key = min(self._buckets, key=lambda k: self._buckets[k].updated_at)
        del self._buckets[oldest_key]

    async def acquire_shared(self, key: str, *, refund: bool = False) -> None:
        """Consume one token for ``key`` from the Redis bucket all workers share.

        Falls back to this worker's in-memory bucket when Redis is not configured
        or the call fails: an outage must degrade the limit, not the login page.
        ``refund`` gives back one token an earlier call took instead.
        """
        if not self.enabled:
            return
        client = cache.get_async_client()
        if client is None:
            self._acquire_or_refund(key, refund=refund)
            return
        # A full bucket refills in ``per_seconds``; past that the stored state
        # is indistinguishable from a fresh one, so it can expire.
        ttl = math.ceil(self.per_seconds) + 1
        try:
            reply = await client.eval(
                _TAKE_TOKEN_LUA,
                1,
                f"tripl:ratelimit:{key}",
                str(self.capacity),
                repr(self._rate),
                str(ttl),
                "1" if refund else "0",
            )
            wait = float(reply)
        except Exception as exc:  # noqa: BLE001
            logger.warning("redis rate limit failed, using the in-memory bucket: %s", exc)
            self._acquire_or_refund(key, refund=refund)
            return
        if wait > 0:
            raise RateLimitExceeded(retry_after_seconds=wait)

    def _acquire_or_refund(self, key: str, *, refund: bool) -> None:
        if refund:
            self.refund(key)
        else:
            self.acquire(key)

    def reset(self) -> None:
        """Drop all bucket state. Intended for tests."""
        with self._lock:
            self._buckets.clear()


def _client_key(request: Request, route: str) -> str:
    # Ignore proxy IP headers by default: a caller who rotates X-Forwarded-For
    # gets a fresh bucket per request. Enable rate_limit_trust_forwarded_for only
    # behind a proxy that overwrites these headers: one passed through unchanged
    # can be forged. Keep the order:
    # 1. rate_limit_client_ip_header. The edge sets it, so it stays right when an
    #    inner proxy rewrites X-Real-IP to its own peer.
    # 2. X-Real-IP, which the proxy overwrites with the client address.
    # 3. The rightmost X-Forwarded-For entry. The client can invent the rest.
    #    Behind several proxies it is the previous hop, so that hop's clients
    #    share one bucket. This is the safe failure.
    if settings.rate_limit_trust_forwarded_for:
        header = settings.rate_limit_client_ip_header.strip()
        if header:
            # Only the rightmost entry counts, so naming an appended list header
            # such as X-Forwarded-For cannot let a client pick its own bucket; a
            # single-value header like CF-Connecting-IP is unaffected.
            client_ip = request.headers.get(header, "").rsplit(",", 1)[-1].strip()
            if client_ip:
                return f"{route}:{client_ip}"
        real_ip = request.headers.get("x-real-ip", "").strip()
        if real_ip:
            return f"{route}:{real_ip}"
        nearest = request.headers.get("x-forwarded-for", "").rsplit(",", 1)[-1].strip()
        if nearest:
            return f"{route}:{nearest}"
    ip = request.client.host if request.client is not None else "unknown"
    return f"{route}:{ip}"


def limiter_for(configured: int, *, per_seconds: float, name: str) -> TokenBucketLimiter:
    """Build a limiter for a configured per-window count (``0`` disables it).

    Public for extensions (used with :func:`enforce`, :func:`allow`, or
    :func:`retry_after_for_key`). ``name`` prefixes Redis keys and must be
    unique across core and extensions.
    """
    enabled = configured > 0
    return TokenBucketLimiter(
        capacity=configured if enabled else 1,
        per_seconds=per_seconds,
        name=name,
        enabled=enabled,
    )


login_rate_limiter = limiter_for(
    settings.rate_limit_login_per_minute, per_seconds=60.0, name="login"
)

# Password reset (request and confirm) and the verify-email redemption each
# draw on their own bucket, so neither can use up the sign-in quota (a caller
# who hits them from one address must not lock the same address out of
# logging in) and sign-in attempts cannot starve them. They reuse the login
# limit's configured value: there is no operational reason to tune them apart.
password_reset_rate_limiter = limiter_for(
    settings.rate_limit_login_per_minute, per_seconds=60.0, name="password_reset"
)

verify_email_confirm_rate_limiter = limiter_for(
    settings.rate_limit_login_per_minute, per_seconds=60.0, name="verify_email_confirm"
)

# Failed-login throttles per account, keyed on a hash of the normalized email.
# An address with no account is throttled the same way, so a 429 reveals nothing.
# Take the token before checking the password: otherwise concurrent guesses all
# pass on one free token. It is given back unless the password was wrong.
# 5 per 15 minutes per account and address stops one guessing address without
# locking out the owner's. 30 per 15 minutes per account caps guessing from many
# addresses. That cap is firm only with ``REDIS_URL``: a flood of emails can
# evict in-memory buckets.
LOGIN_FAILURE_WINDOW_SECONDS = 900.0
LOGIN_ACCOUNT_RATE_LIMIT_PER_WINDOW = 30
LOGIN_ACCOUNT_IP_RATE_LIMIT_PER_WINDOW = 5

login_account_rate_limiter = limiter_for(
    LOGIN_ACCOUNT_RATE_LIMIT_PER_WINDOW,
    per_seconds=LOGIN_FAILURE_WINDOW_SECONDS,
    name="login_account",
)

login_account_ip_rate_limiter = limiter_for(
    LOGIN_ACCOUNT_IP_RATE_LIMIT_PER_WINDOW,
    per_seconds=LOGIN_FAILURE_WINDOW_SECONDS,
    name="login_account_ip",
)

register_rate_limiter = limiter_for(
    settings.rate_limit_register_per_hour, per_seconds=3600.0, name="register"
)

# Fixed per-IP cap for unauthenticated reads (/auth/status, the invitation
# preview, an extension's cheap reads). Generous, because an office behind one
# address loads the sign-in page at once and an empty bucket hides its sign-in
# buttons. Its own bucket, so probing status cannot consume login or register
# quota. A module constant, not a setting: nobody has a reason to tune it.
STATUS_RATE_LIMIT_PER_MINUTE = 300

status_rate_limiter = limiter_for(STATUS_RATE_LIMIT_PER_MINUTE, per_seconds=60.0, name="status")

# Redeeming an invitation (``/auth/invitations/{token}/accept``): its own
# hourly bucket rather than sign-up's 3 an hour, so a team invited together
# from one office address can all join in the same hour. The single-use,
# expiring token is the real gate; this bucket only caps account creation
# from one address. A module constant for the same reason as the status one.
INVITATION_ACCEPT_RATE_LIMIT_PER_HOUR = 30

invitation_accept_rate_limiter = limiter_for(
    INVITATION_ACCEPT_RATE_LIMIT_PER_HOUR, per_seconds=3600.0, name="invitation_accept"
)

# ``/auth/verify-email/request`` sends a mail through the operator's relay each
# time it is accepted, so it gets its own small hourly bucket: resending never
# consumes login/register quota, and a signed-in caller cannot turn the relay
# into a mail cannon. A module constant for the same reason as the status one.
VERIFY_EMAIL_RATE_LIMIT_PER_HOUR = 10

verify_email_rate_limiter = limiter_for(
    VERIFY_EMAIL_RATE_LIMIT_PER_HOUR, per_seconds=3600.0, name="verify_email"
)


# Shared bucket for provider sign-in /start and /callback (Google, OIDC, and
# extensions), separate from password login so two-request OAuth round trips do
# not consume the 5/min login quota. Callbacks redirect via ``allow`` instead of
# returning 429. Configured by ``rate_limit_sso_per_minute`` (0 disables).
SSO_RATE_LIMIT_PER_MINUTE = settings.rate_limit_sso_per_minute

sso_rate_limiter = limiter_for(SSO_RATE_LIMIT_PER_MINUTE, per_seconds=60.0, name="sso")


# Note editor ``[[`` / ``@`` link picker: keyed on signed-in user so colleagues
# behind one NAT do not share quota. Generous for debounced typing while capping
# scripts hammering the membership-gated lookups behind it.
DOC_LINK_SUGGESTIONS_RATE_LIMIT_PER_MINUTE = 240

doc_link_suggestions_rate_limiter = limiter_for(
    DOC_LINK_SUGGESTIONS_RATE_LIMIT_PER_MINUTE, per_seconds=60.0, name="doc_link_suggestions"
)


# Event attachment uploads, keyed on the signed-in USER: each one writes up to
# PHOTO_MAX_SIZE_MB to shared storage. Configured by
# ``rate_limit_photo_upload_per_hour`` (0 disables).
photo_upload_rate_limiter = limiter_for(
    settings.rate_limit_photo_upload_per_hour, per_seconds=3600.0, name="photo_upload"
)


def reset_rate_limiters() -> None:
    """Drop the bucket state of every limiter alive, the core's and extensions'. For tests."""
    for limiter in list(_LIMITERS):
        limiter.reset()


async def retry_after_for_key(limiter: TokenBucketLimiter, key: str) -> int | None:
    """Consume a token for ``key``; return wait seconds if empty, else ``None``.

    Used for non-IP keys (signed-in user, provisioning token). Returns ``None``
    when limiting is disabled.
    """
    if not settings.rate_limit_enabled or not limiter.enabled:
        return None
    try:
        await limiter.acquire_shared(f"{limiter.name}:{key}")
    except RateLimitExceeded as exc:
        return max(1, int(exc.retry_after_seconds + 0.999))
    return None


def _login_failure_keys(request: Request, account: str) -> list[tuple[TokenBucketLimiter, str]]:
    ip_key = _client_key(request, login_account_ip_rate_limiter.name)
    return [
        (login_account_rate_limiter, f"{login_account_rate_limiter.name}:{account}"),
        (login_account_ip_rate_limiter, f"{ip_key}:{account}"),
    ]


async def reserve_login_attempt(request: Request, account: str) -> int | None:
    """Take a token from both failed-login buckets for ``account`` (email digest).

    Returns ``None`` if allowed (call :func:`release_login_attempt` unless the
    password fails), or retry-after seconds if denied (holding no tokens).
    """
    if not settings.rate_limit_enabled:
        return None
    waits: list[float] = []
    taken: list[tuple[TokenBucketLimiter, str]] = []
    for limiter, key in _login_failure_keys(request, account):
        try:
            await limiter.acquire_shared(key)
        except RateLimitExceeded as exc:
            waits.append(exc.retry_after_seconds)
        else:
            taken.append((limiter, key))
    if not waits:
        return None
    for limiter, key in taken:
        await limiter.acquire_shared(key, refund=True)
    return max(1, int(max(waits) + 0.999))


async def release_login_attempt(request: Request, account: str) -> None:
    """Give back the tokens :func:`reserve_login_attempt` took for ``account``."""
    if not settings.rate_limit_enabled:
        return
    for limiter, key in _login_failure_keys(request, account):
        await limiter.acquire_shared(key, refund=True)


async def allow(limiter: TokenBucketLimiter, request: Request) -> bool:
    """Take a token for ``request``; ``False`` when the bucket is empty.

    For a route that answers an exhausted bucket its own way (a redirect)
    instead of :func:`enforce`'s 429.
    """
    if not settings.rate_limit_enabled or not limiter.enabled:
        return True
    try:
        await limiter.acquire_shared(_client_key(request, limiter.name))
    except RateLimitExceeded:
        return False
    return True


def enforce(limiter: TokenBucketLimiter) -> Callable[[Request], Awaitable[None]]:
    """FastAPI dependency that applies ``limiter`` to the inbound request."""

    async def dependency(request: Request) -> None:
        if not settings.rate_limit_enabled or not limiter.enabled:
            return
        key = _client_key(request, limiter.name)
        try:
            await limiter.acquire_shared(key)
        except RateLimitExceeded as exc:
            from fastapi import HTTPException

            retry_after = max(1, int(exc.retry_after_seconds + 0.999))
            raise HTTPException(
                status_code=429,
                detail="Too many requests; please retry shortly.",
                headers={"Retry-After": str(retry_after)},
            ) from exc

    return dependency
