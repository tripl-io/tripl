"""In-process token-bucket rate limiter for auth endpoints.

Scope: protect login, registration, status, invitations, and password-reset
routes from abuse by a single source IP. Each limiter is keyed on the client
IP plus its limiter name; routes using the same limiter share a quota. The
failed-login throttle is the exception: it is keyed on the target account.

When ``REDIS_URL`` is set the buckets live in Redis, so every worker (and
every replica pointed at the same Redis) draws on one quota per client. Without
Redis — or while Redis is unreachable — each worker falls back to its own
in-memory bucket, which multiplies the effective limit by the worker count;
the limits are then defence in depth rather than an aggregate cap.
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
    """Refilling token bucket. ``capacity`` is the burst, ``per_seconds`` the refill window.

    A limiter built with ``enabled=False`` represents a route whose configured
    per-window count is 0 (rate limiting disabled for that route). Its
    :meth:`acquire` is a no-op, so the dependency wiring stays uniform whether
    or not the route is limited.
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
    # By default ignore proxy-supplied client-IP headers: a raw X-Forwarded-For
    # is attacker-controlled, so honouring it lets a caller rotate the header per
    # request and land each one in a fresh bucket, fully bypassing the limit.
    # Only trust proxy headers when explicitly enabled (rate_limit_trust_-
    # forwarded_for), and even then only behind a proxy that *overwrites* them.
    #
    # When trust is enabled and the operator named a client-IP header
    # (rate_limit_client_ip_header, e.g. Cloudflare's CF-Connecting-IP), that
    # header comes first: the edge sets it to the one address it saw, so it
    # holds when a proxy in between rewrites X-Real-IP to its own peer. Without
    # it, or when the request lacks it, we prefer X-Real-IP: the shipped nginx
    # config sets it to $remote_addr on every request, so it carries exactly one
    # value the client cannot influence. Only when X-Real-IP is absent do we fall back to
    # the RIGHTMOST X-Forwarded-For entry, the one the nearest proxy appended.
    # Everything left of it arrived from the client and may be invented: keying
    # on the leftmost entry gave a client behind an appending proxy a fresh
    # bucket per request. Behind more than one proxy the rightmost entry is the
    # previous hop, so its clients share one bucket; that is the safe failure.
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
    """Build a limiter for a configured per-window count.

    A configured value of ``0`` disables rate limiting on that route (per the
    ``config`` docstring); it is represented as a disabled limiter whose
    ``acquire`` is a no-op, so callers keep the same wiring either way.

    Public: an extension builds the limiters for its own routes with it and
    applies them with :func:`enforce`, :func:`allow` or
    :func:`retry_after_for_key`. ``name`` is the bucket's key prefix (in Redis
    too), so it must be unique across the core and every extension.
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

# FAILED password sign-ins per ACCOUNT, whatever address they come from: the
# per-IP bucket alone lets a botnet guess one account's password from many
# addresses. Keyed on a hash of the normalised e-mail, so an address with no
# account is throttled exactly like one that has (the 429 reveals nothing).
# Two buckets. An attempt takes a token from both BEFORE the password is
# checked, so the atomic take decides admission even under a burst of
# concurrent guesses; the token is given back unless the password was wrong
# (a right password from a free bucket costs nothing):
#  - per account AND client address: 5 failures per 15 minutes, so one address
#    that guesses is shut out quickly and cannot affect the owner's address;
#  - per account: a ceiling of 30 failures per 15 minutes (one more every 30
#    seconds), about 2900 guesses a day, impractical against a real password.
#    Holding it empty takes a steady stream of failures from many addresses,
#    which the per-address bucket makes costly.
# Module constants for the same reason as the status limit;
# ``rate_limit_enabled`` switches both off with the rest. Without Redis the
# buckets live in each worker's memory, which can be evicted under a flood of
# distinct e-mails: the account ceiling is firm only with ``REDIS_URL`` set.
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

# ``/auth/status`` is an unauthenticated read the login screen queries before
# anyone signs in, so it gets a fixed per-IP limit. Generous because a crowd
# behind one address (conference Wi-Fi, an office NAT) loads the sign-in page
# at once, and an exhausted bucket costs the page its sign-in buttons; the
# handler serves a short-lived cached answer, so the limit is a ceiling on
# abuse, not the database guard. The invitation preview (and an extension's
# cheap unauthenticated reads) share this bucket. A module constant rather than
# an env knob on purpose: there is no operational reason to tune it. It is a
# SEPARATE limiter with its own "status" key prefix, so probing /auth/status
# can never consume login/register quota (and vice versa).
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


# Signing in through a provider: the instance-wide Google and OIDC sign-in's
# ``/start`` and ``/callback`` share this bucket (and so does an extension's own
# provider sign-in), apart from the password-login one, so one round trip
# through the identity provider (two requests) never eats the 5/min a password
# sign-in has. The callback answers an exhausted bucket with a redirect, not a
# 429 body (:func:`allow`): the browser is mid-redirect from the provider there.
# Configured by ``rate_limit_sso_per_minute`` (0 disables); the constant keeps
# the configured value for extensions and their tests.
SSO_RATE_LIMIT_PER_MINUTE = settings.rate_limit_sso_per_minute

sso_rate_limiter = limiter_for(SSO_RATE_LIMIT_PER_MINUTE, per_seconds=60.0, name="sso")


# The note editor's ``[[`` / ``@`` link picker (F24 part 2): keyed on the signed-in
# USER (a debounced picker fires a few requests per second while someone types),
# so colleagues behind one NAT never share a quota. Generous for typing, and a
# ceiling on a script hammering the membership-gated lookups behind it.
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
    """Take a token from ``limiter``'s bucket for ``key``; seconds to wait when it is empty.

    For callers keyed on something other than the client address (the
    signed-in user, a provisioning token). ``None`` when the token was taken or
    limiting is off.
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
    """Take a token from both failed-login buckets for ``account``.

    Returns ``None`` when the attempt may go ahead (both tokens held: release
    them with :func:`release_login_attempt` unless the password turns out
    wrong), or the seconds until it may be tried again (nothing held).
    ``account`` is the digest of the normalised e-mail, never the address.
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
