"""Queue and scheduler exceptions (leaf module — no task imports)."""

from __future__ import annotations

from datetime import datetime


class SoftTimeLimitExceeded(Exception):
    """Raised in a child worker process on SIGUSR1 when the soft limit elapses."""


class RetryTask(Exception):
    """Raised by a task (via ``ctx.retry(...)``) to re-queue itself with backoff."""

    def __init__(
        self,
        exc: BaseException | None = None,
        *,
        countdown: float | None = None,
        run_at: datetime | None = None,
        max_retries: int | None = None,
    ) -> None:
        message = str(exc) if exc is not None else "task requested retry"
        super().__init__(message)
        self.exc = exc
        self.countdown = countdown
        self.run_at = run_at
        self.max_retries = max_retries


class DeferTask(Exception):
    """Raised when a domain lease is still held by another run.

    Re-queues the job for ``run_at`` without consuming ``retry_count`` or
    recording a failure.
    """

    def __init__(self, run_at: datetime, reason: str = "") -> None:
        super().__init__(reason or f"deferred until {run_at.isoformat()}")
        self.run_at = run_at
        self.reason = reason
