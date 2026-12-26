"""What a background task is called and how the queue may run it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

LaneName = Literal["fast", "warehouse"]


@dataclass(frozen=True)
class TaskSpec:
    """Name and execution policy of one task.

    ``name`` is a wire identifier, not a module path: queued jobs carry it, so
    renaming one strands the jobs in flight.
    """

    name: str
    lane: LaneName = "fast"
    max_retries: int = 3
    default_retry_delay: float = 30
    retry_backoff: bool | float = False
    retry_backoff_max: float = 600.0
    retry_jitter: bool = True
    soft_time_limit: int = 55 * 60
    time_limit: int = 60 * 60
