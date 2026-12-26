"""Leaf task registry for ``@worker_task``.

This module MUST stay a pure leaf — never import any ``tripl.worker.tasks.*``
module here: every task module imports ``worker_task`` from it.
"""

from __future__ import annotations

import types
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, NoReturn, Unpack

from tripl.jobs.queue import EnqueuedJob, EnqueueOptions, enqueue_sync
from tripl.jobs.spec import LaneName, TaskSpec
from tripl.worker.exceptions import RetryTask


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
class EagerResult:
    """Minimal result handle returned by ``TaskHandle.apply(...)``."""

    id: str
    result: Any


class TaskHandle:
    """Wrapper around a registered worker task function.

    Calling the handle directly invokes the wrapped function synchronously
    in-process (passing a ``TaskContext`` when ``bind=True``). ``.delay(...)``
    and ``.apply_async(...)`` enqueue synchronously via ``tripl.jobs.queue``.
    """

    def __init__(
        self,
        fn: Callable[..., Any],
        spec: TaskSpec,
        *,
        bind: bool = False,
        autoretry_for: tuple[type[BaseException], ...] = (),
    ) -> None:
        self.fn = fn
        self.spec = spec
        self.bind = bind
        self.autoretry_for = autoretry_for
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
        if bind:
            self.run: Callable[..., Any] = types.MethodType(
                fn, TaskContext(task_id="inline", retries=0)
            )
        else:
            self.run = fn

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if self.bind:
            ctx = TaskContext(task_id="inline", retries=0)
            return self.fn(ctx, *args, **kwargs)
        return self.fn(*args, **kwargs)

    def invoke(self, ctx: TaskContext, *args: Any, **kwargs: Any) -> Any:
        """Run the wrapped task function inside a worker with an explicit context."""
        if self.bind:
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
        return enqueue_sync(self.spec, *args, kwargs=kwargs)

    def apply_async(
        self, args: tuple[Any, ...] | list[Any] = (), **options: Unpack[EnqueueOptions]
    ) -> EnqueuedJob:
        return enqueue_sync(self.spec, *args, **options)

    def __repr__(self) -> str:
        return f"<TaskHandle {self.name!r} lane={self.lane!r}>"


TASKS: dict[str, TaskHandle] = {}


def worker_task(
    spec: TaskSpec,
    *,
    bind: bool = False,
    autoretry_for: tuple[type[BaseException], ...] = (),
) -> Callable[[Callable[..., Any]], TaskHandle]:
    """Register a synchronous function as the body of the background task ``spec``."""

    def _register(func: Callable[..., Any]) -> TaskHandle:
        handle = TaskHandle(func, spec, bind=bind, autoretry_for=autoretry_for)
        TASKS[spec.name] = handle
        return handle

    return _register
