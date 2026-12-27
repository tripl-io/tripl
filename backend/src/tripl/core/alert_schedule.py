"""Wall-clock 5-field cron schedules for alert digest delivery in a project's IANA timezone.

Supports ``*``, ``*/15``, ``9,17``, ``mon-fri``, month names, and ``0..7`` day-of-week
(folding ``7`` onto ``0``).

DST contract:
- Candidate instants are compared in UTC because local wall time is not monotonic across folds.
- On the autumn fold, a repeated wall time gives two UTC instants and both fire. The flusher
  claims any instant later than the last one it claimed, so it does not collapse the pair.
- On the spring gap, a nonexistent local time resolves forward only (``fold=0``), never backward
  (``fold=1``), so a digest never fires early before its window closes.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

__all__ = [
    "MAX_CRON_EXPRESSION_LENGTH",
    "CronSpec",
    "next_fire_at",
    "parse_cron",
    "previous_fire_at",
    "resolve_timezone",
    "validate_timezone",
]

# Long enough for any legitimate 5-field expression and short enough that the
# column (String(120)) and the parser can never be used as a memory amplifier.
MAX_CRON_EXPRESSION_LENGTH = 120

# Bounds the backwards walk when a watermark is very old or a cron is very
# sparse (``0 0 1 1 *`` fires once a year). Past this we report "no fire",
# which the flusher treats as "nothing due" rather than as an error.
_MAX_LOOKBACK_DAYS = 400
_MAX_LOOKAHEAD_DAYS = 400

_FIELD_NAMES = ("minute", "hour", "day-of-month", "month", "day-of-week")

_MONTH_NAMES: dict[str, int] = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

_WEEKDAY_NAMES: dict[str, int] = {
    "sun": 0,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
}


@dataclass(frozen=True)
class CronSpec:
    """A parsed 5-field cron expression.

    ``dom_restricted`` and ``dow_restricted`` record whether each day field was
    not ``*``. When both are restricted, standard cron matches if either hits.
    """

    expression: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days_of_month: frozenset[int]
    months: frozenset[int]
    days_of_week: frozenset[int]
    dom_restricted: bool
    dow_restricted: bool


def _parse_atom(
    token: str,
    min_val: int,
    max_val: int,
    names: dict[str, int] | None,
) -> int:
    lowered = token.strip().lower()
    if not lowered:
        raise ValueError("empty value")
    if names is not None and lowered in names:
        return names[lowered]
    if not lowered.isdigit():
        raise ValueError(f"invalid literal {token!r}")
    value = int(lowered)
    if value < min_val or value > max_val:
        raise ValueError(f"value {value} out of range {min_val}..{max_val}")
    return value


def _parse_field(
    raw: str,
    min_val: int,
    max_val: int,
    field_name: str,
    names: dict[str, int] | None = None,
) -> frozenset[int]:
    try:
        text = raw.strip()
        if not text:
            raise ValueError("empty field")
        values: set[int] = set()
        for part in text.split(","):
            piece = part.strip()
            if not piece:
                raise ValueError("empty list item")
            if "/" in piece:
                range_part, step_part = piece.split("/", 1)
                if "/" in step_part or not step_part.isdigit():
                    raise ValueError(f"invalid step {step_part!r}")
                step = int(step_part)
                if step < 1 or step > (max_val - min_val + 1):
                    raise ValueError(f"step {step} out of range")
            else:
                range_part = piece
                step = 1

            if range_part == "*":
                start, end = min_val, max_val
            elif "-" in range_part:
                start_s, end_s = range_part.split("-", 1)
                if "-" in end_s:
                    raise ValueError(f"invalid range {range_part!r}")
                start = _parse_atom(start_s, min_val, max_val, names)
                end = _parse_atom(end_s, min_val, max_val, names)
                if start > end:
                    raise ValueError(f"range start {start} exceeds end {end}")
            else:
                start = _parse_atom(range_part, min_val, max_val, names)
                end = max_val if "/" in piece else start

            values.update(range(start, end + 1, step))
        if not values:
            raise ValueError("empty value set")
        return frozenset(values)
    except ValueError as exc:
        raise ValueError(f"Invalid {field_name} field {raw!r}: {exc}") from exc


def parse_cron(expression: str) -> CronSpec:
    """Parse a 5-field cron expression, or raise ``ValueError``.

    The error message always names the offending field, because this doubles
    as the API-level validator for a user-typed string.
    """
    if len(expression) > MAX_CRON_EXPRESSION_LENGTH:
        raise ValueError(
            f"Cron expression must be at most {MAX_CRON_EXPRESSION_LENGTH} characters, "
            f"got {len(expression)}"
        )
    fields = expression.split()
    if len(fields) != 5:
        raise ValueError(
            f"Cron expression must have 5 fields "
            f"({' '.join(_FIELD_NAMES)}), got {len(fields)}: {expression!r}"
        )
    minute, hour, day_of_month, month, day_of_week = fields
    # Standard cron accepts 7 as Sunday; parse day-of-week over 0..7 and fold 7
    # onto 0 afterwards so literals, lists, ranges (`1-7`, `6-7`), steps and
    # weekday names all work uniformly while `8` is still rejected.
    days_of_week = frozenset(
        0 if day == 7 else day
        for day in _parse_field(day_of_week, 0, 7, "day-of-week", _WEEKDAY_NAMES)
    )
    return CronSpec(
        expression=expression,
        minutes=_parse_field(minute, 0, 59, "minute"),
        hours=_parse_field(hour, 0, 23, "hour"),
        days_of_month=_parse_field(day_of_month, 1, 31, "day-of-month"),
        months=_parse_field(month, 1, 12, "month", _MONTH_NAMES),
        days_of_week=days_of_week,
        dom_restricted=day_of_month.strip() != "*",
        dow_restricted=day_of_week.strip() != "*",
    )


def validate_timezone(name: str) -> str:
    """Return ``name`` if it is a resolvable IANA zone, else raise ``ValueError``."""
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Unknown timezone {name!r}") from exc
    return name


def resolve_timezone(name: str | None) -> ZoneInfo:
    """Resolve a project timezone, falling back to UTC for an unusable value.

    The flusher must never let one project's bad timezone string stop every
    other project's digest, so resolution degrades instead of raising.
    """
    if not name:
        return ZoneInfo("UTC")
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError, ValueError:
        return ZoneInfo("UTC")


def _day_matches(spec: CronSpec, day: _dt.date) -> bool:
    if day.month not in spec.months:
        return False
    dom_hit = day.day in spec.days_of_month
    # cron weekdays are 0=Sunday; isoweekday() is 1=Monday..7=Sunday.
    dow_hit = (day.isoweekday() % 7) in spec.days_of_week
    if spec.dom_restricted and spec.dow_restricted:
        return dom_hit or dow_hit
    return dom_hit and dow_hit


def _utc_instants(day: _dt.date, hour: int, minute: int, tz: ZoneInfo) -> list[_dt.datetime]:
    """Return every distinct UTC instant the given local wall time maps to.

    Autumn fold returns both: keeping only ``fold=0`` drops a real hourly fire.
    Spring gap keeps only forward ``fold=0`` so digests never fire early; a gap is
    detected when round-tripping ``first`` back into ``tz`` changes the wall time.
    """
    naive = _dt.datetime(day.year, day.month, day.day, hour, minute)
    first = naive.replace(tzinfo=tz, fold=0).astimezone(_dt.UTC)
    second = naive.replace(tzinfo=tz, fold=1).astimezone(_dt.UTC)
    if first == second:
        return [first]
    if first.astimezone(tz).replace(tzinfo=None) != naive:
        # Spring gap, not autumn fold: ``second`` is the backwards resolution.
        return [first]
    return [first, second]


def _matching_days(
    spec: CronSpec,
    *,
    start: _dt.date,
    horizon: int,
    backwards: bool,
) -> list[_dt.date]:
    step = -1 if backwards else 1
    return [
        day
        for day in (start + _dt.timedelta(days=step * offset) for offset in range(horizon))
        if _day_matches(spec, day)
    ]


def previous_fire_at(
    expression: str,
    *,
    tz_name: str | None,
    now: _dt.datetime,
    not_before: _dt.datetime | None = None,
) -> _dt.datetime | None:
    """Return the most recent fire instant at or before ``now``, as aware UTC.

    ``not_before`` bounds the backwards walk so sparse crons (such as
    ``0 0 1 1 *``) do not scan a full year on every tick.
    """
    spec = parse_cron(expression)
    tz = resolve_timezone(tz_name)
    now_utc = now.astimezone(_dt.UTC)

    horizon = _MAX_LOOKBACK_DAYS
    if not_before is not None:
        elapsed_days = (now_utc - not_before.astimezone(_dt.UTC)).days
        horizon = min(_MAX_LOOKBACK_DAYS, max(2, elapsed_days + 2))

    # Start one day ahead: a zone east of UTC can already be on tomorrow's
    # local date while ``now`` in UTC is still on today's.
    start = (now_utc.astimezone(tz) + _dt.timedelta(days=1)).date()
    for day in _matching_days(spec, start=start, horizon=horizon + 1, backwards=True):
        candidates = [
            instant
            for hour in spec.hours
            for minute in spec.minutes
            for instant in _utc_instants(day, hour, minute, tz)
            if instant <= now_utc
        ]
        if candidates:
            return max(candidates)
    return None


def next_fire_at(
    expression: str,
    *,
    tz_name: str | None,
    after: _dt.datetime,
) -> _dt.datetime | None:
    """The first fire instant strictly after ``after``, as aware UTC.

    Used for the "next digest at" preview in the API and to evaluate a rule's
    cooldown against the moment a held alert will actually be delivered rather
    than the moment it was buffered.
    """
    spec = parse_cron(expression)
    tz = resolve_timezone(tz_name)
    after_utc = after.astimezone(_dt.UTC)

    # Start one day back for the same reason previous_fire_at starts one ahead.
    start = (after_utc.astimezone(tz) - _dt.timedelta(days=1)).date()
    for day in _matching_days(spec, start=start, horizon=_MAX_LOOKAHEAD_DAYS, backwards=False):
        candidates = [
            instant
            for hour in spec.hours
            for minute in spec.minutes
            for instant in _utc_instants(day, hour, minute, tz)
            if instant > after_utc
        ]
        if candidates:
            return min(candidates)
    return None
