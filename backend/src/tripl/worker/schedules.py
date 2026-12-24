"""Pure-Python periodic schedule definitions for the PostgreSQL scheduler."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from tripl.core.alert_schedule import CronSpec, next_fire_at, parse_cron

CatchupPolicy = Literal["skip", "coalesce_one"]


def _field_str(value: str | int) -> str:
    return str(value).strip()


class CronSchedule:
    """Standard 5-field UTC cron schedule backed by ``tripl.core.alert_schedule``."""

    def __init__(
        self,
        minute: str | int = "*",
        hour: str | int = "*",
        day_of_week: str | int = "*",
        day_of_month: str | int = "*",
        month_of_year: str | int = "*",
    ) -> None:
        expression = " ".join(
            (
                _field_str(minute),
                _field_str(hour),
                _field_str(day_of_month),
                _field_str(month_of_year),
                _field_str(day_of_week),
            )
        )
        self._spec: CronSpec = parse_cron(expression)

    @property
    def spec(self) -> CronSpec:
        return self._spec

    @property
    def expression(self) -> str:
        return self._spec.expression

    @property
    def minute(self) -> frozenset[int]:
        return self._spec.minutes

    @property
    def hour(self) -> frozenset[int]:
        return self._spec.hours

    @property
    def day_of_month(self) -> frozenset[int]:
        return self._spec.days_of_month

    @property
    def month_of_year(self) -> frozenset[int]:
        return self._spec.months

    @property
    def day_of_week(self) -> frozenset[int]:
        return self._spec.days_of_week

    def next_run_after(self, after_utc: datetime) -> datetime:
        base = after_utc.astimezone(UTC)
        nxt = next_fire_at(self._spec.expression, tz_name="UTC", after=base)
        if nxt is None:
            raise ValueError(
                f"Cron schedule {self._spec.expression!r} has no upcoming fire instant"
            )
        return nxt

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, CronSchedule):
            return NotImplemented
        return self._spec == other._spec

    def __hash__(self) -> int:
        return hash(self._spec)

    def __repr__(self) -> str:
        return f"CronSchedule({self._spec.expression!r})"


@dataclass(frozen=True)
class IntervalSchedule:
    """Fixed-interval schedule in seconds (e.g. 30-second outbox pollers)."""

    every_seconds: int

    def __post_init__(self) -> None:
        if isinstance(self.every_seconds, bool) or self.every_seconds < 1:
            raise ValueError(f"every_seconds must be a positive int, got {self.every_seconds!r}")

    def next_run_after(self, after_utc: datetime) -> datetime:
        return after_utc.astimezone(UTC) + timedelta(seconds=self.every_seconds)


@dataclass(frozen=True)
class ScheduleEntry:
    """One periodic task entry owned by the database-backed scheduler."""

    name: str
    task: str
    schedule: CronSchedule | IntervalSchedule
    args: tuple[Any, ...] = ()
    kwargs: dict[str, Any] = field(default_factory=dict)
    expires_seconds: int | None = None
    catchup: CatchupPolicy | None = None

    def resolved_catchup(self) -> CatchupPolicy:
        if self.catchup is not None:
            return self.catchup
        return "skip" if self.expires_seconds is not None else "coalesce_one"
