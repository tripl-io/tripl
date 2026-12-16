"""One-to-one incident scoring for dense, timestamp-labelled series."""

from collections import deque
from statistics import median
from typing import Any

from .cases import Case

_WINDOW_SECONDS = 3600
_WEEK_SECONDS = 7 * 24 * 3600


type Matches = dict[tuple[int, int], float]


def _match(case: Case, alerts: list[bool]) -> tuple[int, int, int, dict[int, float]]:
    """Match each onset to the oldest unmatched label in the preceding hour."""
    indices = sorted(case.labels)
    if case.seconds <= 0 or not indices or indices[-1] - indices[0] + 1 != len(indices):
        raise ValueError("incident scoring requires dense labels on a positive time grid")
    pending: deque[int] = deque()
    support = truncated = false_alarms = 0
    matches: dict[int, float] = {}
    previous = False
    for i, alert in zip(indices, alerts, strict=True):
        if case.labels[i] == "anomaly":
            support += 1
            pending.append(i)
            truncated += (indices[-1] - i) < _WINDOW_SECONDS // case.seconds
        elif case.labels[i] != "normal":
            raise ValueError("incident scoring requires anomaly/normal labels")
        while pending and (i - pending[0]) * case.seconds > _WINDOW_SECONDS:
            pending.popleft()
        if alert and not previous:
            if pending:
                event = pending.popleft()
                lag = (i - event) * case.seconds / 60
                matches[event] = lag
            else:
                false_alarms += 1
        previous = alert
    return support, truncated, false_alarms, matches


def episodes(cases: list[Case], alerts: list[bool]) -> dict[str, Any]:
    return score_episodes(cases, alerts)[0]


def score_episodes(cases: list[Case], alerts: list[bool]) -> tuple[dict[str, Any], Matches]:
    """Pool incident scores and observed time across independent series.

    Each anomaly timestamp is one incident. Consecutive alert buckets form one
    episode. A label lacking a possible later scan within the hour is still scored on the observed
    portion of its window and counted in truncated_windows.
    """
    if sum(len(c.labels) for c in cases) != len(alerts):
        raise ValueError("expected one prediction per labelled bucket")
    support = truncated = fp = seconds = offset = 0
    matches: Matches = {}
    for series, case in enumerate(cases):
        size = len(case.labels)
        count, partial, errors, matched = _match(case, alerts[offset : offset + size])
        offset += size
        seconds += size * case.seconds
        support += count
        truncated += partial
        fp += errors
        matches.update({(series, event): lag for event, lag in matched.items()})
    lags = list(matches.values())
    delays = [lag + cases[s].close_delay.get(i, 0) for (s, i), lag in matches.items()]
    tp = len(delays)
    weeks = seconds / _WEEK_SECONDS
    return {
        "support": support,
        "truncated_windows": truncated,
        "tp": tp,
        "fp": fp,
        "fn": support - tp,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / support if support else None,
        "median_bucket_lag_minutes": median(lags) if lags else None,
        "median_delay_minutes": median(delays) if delays else None,
        "series_weeks": weeks,
        "false_alerts_per_series_week": fp / weeks if weeks else None,
    }, matches
