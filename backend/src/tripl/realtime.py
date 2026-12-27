"""Project-scoped one-way server-to-client realtime SSE bus over Redis pub/sub.

Callers publish after committing state so subscribers never see uncommitted
data. When ``REDIS_URL`` is empty or Redis is down, publishes are no-ops and
the SSE stream stays open in ``backend="degraded"`` heartbeat mode so clients
keep polling.

All Redis keys (channel, sequence, epoch, bounded replay ring) use project ID,
never slug, because slugs are unique only within an organization. Reconnecting
clients replay missed events via ``Last-Event-ID``; duplicate replays are safe
because client query invalidation is idempotent.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from tripl import cache

try:
    from redis.exceptions import RedisError
except ImportError:  # pragma: no cover - redis is a hard dependency in practice

    class RedisError(Exception):  # type: ignore[no-redef]
        pass


logger = logging.getLogger(__name__)

# ── Event types (SSE ``event:`` names) ───────────────────────────────────
EVENT_HELLO = "hello"
EVENT_SCAN_JOB_UPDATED = "scan_job.updated"
EVENT_METRIC_COLLECTION_UPDATED = "metric_collection.updated"
EVENT_ACTIVITY_CREATED = "activity.created"
EVENT_SIGNALS_UPDATED = "signals.updated"

# Seconds between heartbeat comments — keeps proxies/load balancers from culling
# an idle stream and lets the endpoint notice a disconnected client.
HEARTBEAT_SECONDS = 15.0
# Per-project replay buffer depth. Small: reconnect replay is a nicety on top of
# idempotent invalidation + the polling fallback, not a delivery guarantee.
BUFFER_SIZE = 50

_CHANNEL_PREFIX = "tripl:events:"


def channel(project_id: uuid.UUID) -> str:
    """Redis pub/sub channel for a project's event stream."""
    return f"{_CHANNEL_PREFIX}{project_id}"


def _buffer_key(project_id: uuid.UUID) -> str:
    return f"{channel(project_id)}:buffer"


def _seq_key(project_id: uuid.UUID) -> str:
    return f"{channel(project_id)}:seq"


def _epoch_key(project_id: uuid.UUID) -> str:
    return f"{channel(project_id)}:epoch"


async def async_drop_project_keys(project_id: uuid.UUID) -> None:
    """Delete a purged project's sequence, epoch and replay ring (async).

    Called after a project row is gone for good (delete, demo reset): its id is
    never reused, so nothing would ever read or overwrite these keys again.
    No-op when Redis is off; never raises.
    """
    client = cache.get_async_client()
    if client is None:
        return
    try:
        await client.delete(_seq_key(project_id), _epoch_key(project_id), _buffer_key(project_id))
    except Exception as exc:  # noqa: BLE001
        logger.warning("realtime key cleanup %s failed: %s", project_id, exc)


def _envelope(seq: int, event_type: str, slug: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": seq,
        "type": event_type,
        "data": {"project_slug": slug, **payload},
    }


# ── Publish (after-commit hooks) ─────────────────────────────────────────


def publish_project_event(
    project_id: uuid.UUID, slug: str, event_type: str, payload: dict[str, Any]
) -> None:
    """Publish an event to a project's channel synchronously (for worker tasks).

    ``project_id`` keys Redis state; ``slug`` is only for the payload. No-op
    when Redis is off and never raises so committed tasks do not fail.
    """
    client = cache.get_sync_client()
    if client is None:
        return
    try:
        seq = int(client.incr(_seq_key(project_id)))
        raw = json.dumps(_envelope(seq, event_type, slug, payload), default=str)
        client.lpush(_buffer_key(project_id), raw)
        client.ltrim(_buffer_key(project_id), 0, BUFFER_SIZE - 1)
        client.publish(channel(project_id), raw)
    except Exception as exc:  # noqa: BLE001
        logger.warning("realtime publish %s/%s failed: %s", project_id, event_type, exc)


@dataclass(frozen=True)
class ResumePoint:
    """Atomic reconnect state read in one Redis transaction.

    ``epoch`` identifies the sequence lifetime so a non-persistent Redis
    restart is detected even after the counter passes the client's cursor.
    ``None`` for ``seq`` or ``epoch`` tells the client to refetch everything.
    """

    seq: int | None
    epoch: str | None
    replay: list[dict[str, Any]]


def _parse_replay(raw_items: Sequence[Any], after_id: int) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for raw in raw_items:  # newest to oldest (LPUSH order)
        try:
            envelope = json.loads(raw)
        except ValueError, TypeError:
            continue
        if isinstance(envelope, dict) and int(envelope.get("id", 0)) > after_id:
            events.append(envelope)
    events.reverse()  # ascending by id
    return events


def _decode(value: Any) -> str | None:
    if value is None:
        return None
    return value.decode() if isinstance(value, bytes) else str(value)


async def read_resume_point(project_id: uuid.UUID, after_id: int | None) -> ResumePoint:
    """Read sequence, epoch, and replay past ``after_id`` in one ``MULTI``.

    Reading atomically prevents a concurrent publish from trimming a promised
    id out of the ring. On error, returns ``seq=None`` so the client resyncs
    instead of treating an empty replay as up to date.
    """
    client = cache.get_async_client()
    if client is None:
        return ResumePoint(seq=None, epoch=None, replay=[])
    try:
        async with client.pipeline(transaction=True) as pipe:
            pipe.setnx(_epoch_key(project_id), uuid.uuid4().hex)
            pipe.get(_seq_key(project_id))
            pipe.get(_epoch_key(project_id))
            pipe.lrange(_buffer_key(project_id), 0, BUFFER_SIZE - 1)
            _created, raw_seq, raw_epoch, raw_items = await pipe.execute()
    except Exception as exc:  # noqa: BLE001
        logger.warning("realtime resume read %s failed: %s", project_id, exc)
        return ResumePoint(seq=None, epoch=None, replay=[])
    seq = int(raw_seq) if raw_seq is not None else 0
    replay = _parse_replay(raw_items or [], after_id) if after_id is not None else []
    return ResumePoint(seq=seq, epoch=_decode(raw_epoch), replay=replay)


def hello_payload(
    slug: str, *, backend: str, seq: int | None, epoch: str | None = None
) -> dict[str, Any]:
    """Build the ``hello`` event body.

    Clients compare ``seq``, ``epoch``, and ``buffer_size`` with their cursor.
    A gap within ``buffer_size`` in the same epoch is replayed next; any wider
    gap, epoch change, lower sequence, or null ``seq`` requires a full refetch.
    """
    return {
        "project_slug": slug,
        "backend": backend,
        "seq": seq,
        "epoch": epoch,
        "buffer_size": BUFFER_SIZE,
    }


@asynccontextmanager
async def subscribed_messages(
    project_id: uuid.UUID,
) -> AsyncIterator[AsyncIterator[dict[str, Any] | None] | None]:
    """Subscribe to a project's Redis channel and yield its live message iterator.

    The subscription is open on entry, so a replay read inside the block misses nothing.
    The context value is ``None`` when Redis is off or the subscribe fails.
    The iterator yields ``None`` after each idle timeout, as a heartbeat.
    On ``RedisError`` it ends instead of raising, so the caller can switch to degraded
    mode without breaking the open HTTP response.
    """
    client = cache.get_async_pubsub_client()
    if client is None:
        yield None
        return
    pubsub = client.pubsub()
    try:
        try:
            await pubsub.subscribe(channel(project_id))
        except RedisError as exc:
            logger.warning("realtime subscribe %s failed: %s", project_id, exc)
            yield None
            return

        async def messages() -> AsyncIterator[dict[str, Any] | None]:
            while True:
                try:
                    message = await pubsub.get_message(
                        ignore_subscribe_messages=True, timeout=HEARTBEAT_SECONDS
                    )
                except RedisError as exc:
                    logger.warning("realtime read %s failed: %s", project_id, exc)
                    return
                if message is None:
                    yield None
                    continue
                try:
                    envelope = json.loads(message.get("data"))
                except ValueError, TypeError:
                    continue
                if isinstance(envelope, dict):
                    yield envelope

        yield messages()
    finally:
        try:
            await pubsub.unsubscribe(channel(project_id))
            await pubsub.aclose()  # type: ignore[no-untyped-call]
        except Exception:
            logger.warning("realtime subscription cleanup failed for %s", project_id, exc_info=True)


async def project_response_stream(
    *,
    project_id: uuid.UUID,
    slug: str,
    last_event_id: int | None,
    is_disconnected: Callable[[], Awaitable[bool]],
    max_messages: int | None,
) -> AsyncIterator[str]:
    """The SSE body for one project: subscribe to its id channel, then greet.

    ``project_id`` keys the channel and replay; ``slug`` is only what the
    ``hello`` event reports, the name the client subscribed with.
    """
    async with subscribed_messages(project_id) as messages:
        # Read AFTER subscribing: every event past ``seq`` then reaches the client
        # live, by replay, or both (de-duplicated by id).
        resume = (
            await read_resume_point(project_id, last_event_id)
            if messages is not None
            else ResumePoint(seq=None, epoch=None, replay=[])
        )
        async for frame in sse_response_stream(
            hello_payload=hello_payload(
                slug,
                backend="redis" if messages else "degraded",
                seq=resume.seq,
                epoch=resume.epoch,
            ),
            replay=resume.replay,
            messages=messages,
            is_disconnected=is_disconnected,
            max_messages=max_messages,
        ):
            yield frame
        # A live subscription only ends when Redis fails. Stay connected in
        # degraded mode so the browser enables its polling fallback without a
        # rapid reconnect loop while Redis remains unavailable.
        if messages is not None and max_messages is None and not await is_disconnected():
            async for frame in sse_response_stream(
                hello_payload=hello_payload(slug, backend="degraded", seq=None),
                replay=[],
                messages=None,
                is_disconnected=is_disconnected,
            ):
                yield frame


# ── SSE formatting + core stream generator ───────────────────────────────


def format_sse_event(envelope: dict[str, Any]) -> str:
    """Render an envelope as an ``id:``/``event:``/``data:`` SSE frame."""
    event_type = str(envelope.get("type", "message"))
    event_id = envelope.get("id")
    data = json.dumps(envelope.get("data", {}), default=str)
    lines = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event_type}")
    lines.append(f"data: {data}")
    return "\n".join(lines) + "\n\n"


def format_sse_comment(text: str) -> str:
    """Render an SSE comment (heartbeat) — ignored by ``EventSource``."""
    return f": {text}\n\n"


async def sse_response_stream(
    *,
    hello_payload: dict[str, Any],
    replay: Sequence[dict[str, Any]],
    messages: AsyncIterator[dict[str, Any] | None] | None,
    heartbeat_seconds: float = HEARTBEAT_SECONDS,
    is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    max_messages: int | None = None,
) -> AsyncIterator[str]:
    """Yield SSE frames: hello, replay, then live events with heartbeats.

    Pass ``messages=None`` for degraded heartbeat-only mode. Never wrap
    ``__anext__`` in ``asyncio.wait_for``: cancelling on timeout finalizes the
    async generator and kills the stream. Returns cleanly on disconnect.
    """
    yield format_sse_event({"id": 0, "type": EVENT_HELLO, "data": hello_payload})
    for envelope in replay:
        yield format_sse_event(envelope)

    if max_messages == 0:
        return

    delivered = 0

    if messages is None:
        # Degraded: keep the socket warm so the client stays connected and polls.
        while max_messages is None or delivered < max_messages:
            if is_disconnected is not None and await is_disconnected():
                return
            await asyncio.sleep(heartbeat_seconds)
            yield format_sse_comment("heartbeat")
            delivered += 1
        return

    async for item in messages:
        if is_disconnected is not None and await is_disconnected():
            return
        if item is None:
            yield format_sse_comment("heartbeat")
        else:
            yield format_sse_event(item)
        delivered += 1
        if max_messages is not None and delivered >= max_messages:
            return
