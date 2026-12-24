"""Leaf task registry for ``@worker_task``.

This module MUST stay a pure leaf — never import any ``tripl.worker.tasks.*``
module here. Task modules import ``worker_task`` directly, which removes the
old ``alerts -> celery_app -> metrics -> alerts`` import cycle for good.
"""

from __future__ import annotations

import types
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, NoReturn, ParamSpec, TypeVar, overload

from tripl.worker.exceptions import RetryTask

LaneName = Literal["fast", "warehouse"]

P = ParamSpec("P")
R = TypeVar("R")

DEFAULT_SOFT_TIME_LIMIT = 55 * 60
DEFAULT_TIME_LIMIT = 60 * 60
DEFAULT_RETRY_DELAY = 30
DEFAULT_MAX_RETRIES = 3


@dataclass(frozen=True)
class TaskRequest:
    """Metadata exposed on ``self.request`` for ``bind=True`` tasks."""

    id: str
    retries: int = 0


class TaskContext:
    """Passed as the first argument to ``bind=True`` tasks."""

    def __init__(self, *, task_id: str, retries: int = 0) -> None:
        self.request = TaskRequest(id=task_id, retries=retries)

    def retry(
        self,
        exc: BaseException | None = None,
        *,
        countdown: float | None = None,
        run_at: datetime | None = None,
        max_retries: int | None = None,
    ) -> NoReturn:
        raise RetryTask(exc=exc, countdown=countdown, run_at=run_at, max_retries=max_retries)


@dataclass(frozen=True)
class EnqueuedJob:
    """Handle returned when a job is enqueued into ``worker_jobs``."""

    job_id: uuid.UUID
    deduplicated: bool = False
    raw_id: str | None = None

    @property
    def id(self) -> str:
        return self.raw_id if self.raw_id is not None else str(self.job_id)


@dataclass(frozen=True)
class EagerResult:
    """Minimal result handle returned by ``TaskHandle.apply(...)``."""

    id: str
    result: Any


@dataclass(frozen=True)
class TaskSpec:
    """Static execution policy attached to a registered task."""

    name: str
    lane: LaneName = "fast"
    bind: bool = False
    max_retries: int = DEFAULT_MAX_RETRIES
    default_retry_delay: float = DEFAULT_RETRY_DELAY
    autoretry_for: tuple[type[BaseException], ...] = ()
    retry_backoff: bool | float = False
    retry_backoff_max: float = 600.0
    retry_jitter: bool = True
    soft_time_limit: int = DEFAULT_SOFT_TIME_LIMIT
    time_limit: int = DEFAULT_TIME_LIMIT


class TaskHandle:
    """Wrapper around a registered worker task function.

    Calling the handle directly invokes the wrapped function synchronously
    in-process (passing a ``TaskContext`` when ``bind=True``). ``.delay(...)``
    and ``.apply_async(...)`` enqueue synchronously via ``tripl.worker.queue``.
    """

    def __init__(self, fn: Callable[..., Any], spec: TaskSpec) -> None:
        self.fn = fn
        self.spec = spec
        self.name = spec.name
        self.__name__ = getattr(fn, "__name__", spec.name)
        self.__doc__ = getattr(fn, "__doc__", None)
        self.__module__ = getattr(fn, "__module__", "")
        self.__wrapped__ = fn
        self.max_retries = spec.max_retries
        self.default_retry_delay = spec.default_retry_delay
        self.soft_time_limit = spec.soft_time_limit
        self.time_limit = spec.time_limit
        self.lane: LaneName = spec.lane
        # Expose the underlying function directly so ``task.run.__globals__``
        # refers to the task module's globals (many unit tests patch module
        # helpers through ``monkeypatch.setitem(task.run.__globals__, ...)``).
        if spec.bind:
            self.run: Callable[..., Any] = types.MethodType(
                fn, TaskContext(task_id="inline", retries=0)
            )
        else:
            self.run = fn

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if self.spec.bind:
            ctx = TaskContext(task_id="inline", retries=0)
            return self.fn(ctx, *args, **kwargs)
        return self.fn(*args, **kwargs)

    def invoke(self, ctx: TaskContext, *args: Any, **kwargs: Any) -> Any:
        """Run the wrapped task function inside a worker with an explicit context."""
        if self.spec.bind:
            return self.fn(ctx, *args, **kwargs)
        return self.fn(*args, **kwargs)

    def apply(
        self,
        args: tuple[Any, ...] | list[Any] = (),
        kwargs: dict[str, Any] | None = None,
        *,
        task_id: str | None = None,
        throw: bool = True,
    ) -> EagerResult:
        """Execute synchronously with an explicit ``self.request.id`` (for unit tests)."""
        del throw
        tid = task_id or str(uuid.uuid4())
        ctx = TaskContext(task_id=tid, retries=0)
        res = self.invoke(ctx, *args, **(kwargs or {}))
        return EagerResult(id=tid, result=res)

    def delay(self, *args: Any, **kwargs: Any) -> EnqueuedJob:
        from tripl.worker.queue import enqueue_sync

        return enqueue_sync(self, *args, kwargs=kwargs or None)

    def apply_async(
        self,
        args: tuple[Any, ...] | list[Any] = (),
        kwargs: dict[str, Any] | None = None,
        *,
        countdown: float | None = None,
        run_at: datetime | None = None,
        organization_id: uuid.UUID | None = None,
        dedup_key: str | None = None,
        expires_seconds: int | None = None,
    ) -> EnqueuedJob:
        from tripl.worker.queue import enqueue_sync

        return enqueue_sync(
            self,
            *args,
            kwargs=kwargs,
            countdown=countdown,
            run_at=run_at,
            organization_id=organization_id,
            dedup_key=dedup_key,
            expires_seconds=expires_seconds,
        )

    def __repr__(self) -> str:
        return f"<TaskHandle {self.name!r} lane={self.lane!r}>"


TASKS: dict[str, TaskHandle] = {}


def get_task(name: str) -> TaskHandle:
    return TASKS[name]


@overload
def worker_task(
    fn: Callable[..., Any],
    /,
) -> TaskHandle: ...


@overload
def worker_task(
    *,
    name: str,
    bind: bool = False,
    lane: LaneName = "fast",
    max_retries: int = DEFAULT_MAX_RETRIES,
    default_retry_delay: float = DEFAULT_RETRY_DELAY,
    autoretry_for: tuple[type[BaseException], ...] = (),
    retry_backoff: bool | float = False,
    retry_backoff_max: float = 600.0,
    retry_jitter: bool = True,
    soft_time_limit: int = DEFAULT_SOFT_TIME_LIMIT,
    time_limit: int = DEFAULT_TIME_LIMIT,
) -> Callable[[Callable[..., Any]], TaskHandle]: ...


def worker_task(
    fn: Callable[..., Any] | None = None,
    /,
    *,
    name: str | None = None,
    bind: bool = False,
    lane: LaneName = "fast",
    max_retries: int = DEFAULT_MAX_RETRIES,
    default_retry_delay: float = DEFAULT_RETRY_DELAY,
    autoretry_for: tuple[type[BaseException], ...] = (),
    retry_backoff: bool | float = False,
    retry_backoff_max: float = 600.0,
    retry_jitter: bool = True,
    soft_time_limit: int = DEFAULT_SOFT_TIME_LIMIT,
    time_limit: int = DEFAULT_TIME_LIMIT,
) -> TaskHandle | Callable[[Callable[..., Any]], TaskHandle]:
    """Register a synchronous function as a background worker task."""

    def _register(func: Callable[..., Any]) -> TaskHandle:
        task_name = name or f"{func.__module__}.{func.__qualname__}"
        spec = TaskSpec(
            name=task_name,
            lane=lane,
            bind=bind,
            max_retries=max_retries,
            default_retry_delay=default_retry_delay,
            autoretry_for=tuple(autoretry_for),
            retry_backoff=retry_backoff,
            retry_backoff_max=retry_backoff_max,
            retry_jitter=retry_jitter,
            soft_time_limit=soft_time_limit,
            time_limit=time_limit,
        )
        handle = TaskHandle(func, spec)
        TASKS[task_name] = handle
        return handle

    if fn is not None:
        return _register(fn)
    return _register
