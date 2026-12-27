from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from tripl.core.bucketing import to_utc
from tripl.core.intervals import INTERVALS

# Default freshness window for an open signal. Projects can override it via
# ProjectAnomalySettings.recent_signal_window_hours, which reaches this module as
# the ``recent_window`` argument below; callers that pass nothing keep this value.
RECENT_SIGNAL_WINDOW = timedelta(hours=24)

# Interval multiplier for ``_freshness_horizon``: caps stopped scans so their
# final anomaly cannot stay open forever, while flooring coarse grids at
# ``max(recent_window, 3 * interval)``. ``worker.tasks.metrics.signals`` must
# not import this constant (pinned by ``test_monitors_summary.py``) and reaches
# it only through :func:`classify_signal_state`.
LATEST_SCAN_STALE_INTERVALS = 3

# Maps ``ScanInterval`` code (for example ``"1d"``) to its duration from ``core.intervals``.
_SCAN_INTERVAL_DELTAS: dict[str, timedelta] = {code: spec.delta for code, spec in INTERVALS.items()}


def scan_interval_to_timedelta(interval: str | None) -> timedelta | None:
    """Map a ScanInterval value (e.g. ``"1d"``) to a ``timedelta``.

    Returns ``None`` for an unknown/absent interval so ``classify_signal_state``
    falls back to the effective recent window as its freshness horizon.
    """
    if interval is None:
        return None
    return _SCAN_INTERVAL_DELTAS.get(str(interval))


def recent_signal_window_from_hours(hours: int | None) -> timedelta | None:
    """Convert a project's configured freshness window in hours to a ``timedelta``.

    Returns ``None`` when unset so callers can pass it directly to
    ``classify_signal_state`` to use ``RECENT_SIGNAL_WINDOW``. Accepts an
    ``int`` rather than an ORM row to avoid a model import here.
    """
    if hours is None:
        return None
    return timedelta(hours=int(hours))


def _freshness_horizon(
    interval: timedelta | None,
    recent_window: timedelta = RECENT_SIGNAL_WINDOW,
) -> timedelta:
    """Return how long an anomaly stays open, floored at ``LATEST_SCAN_STALE_INTERVALS * interval``.

    Settling delays daily and weekly anomalies by at least one bucket, so a bare
    24h window would close them immediately. The floor deliberately overrides a
    shorter ``recent_signal_window_hours``, which would hide every signal of a coarse
    scan. With a 24h window the floor changes nothing on intervals up to 6h.
    """
    if interval is None:
        return recent_window
    return max(recent_window, LATEST_SCAN_STALE_INTERVALS * interval)


def scan_liveness_cutoff(
    *,
    interval: str | None,
    recent_window: timedelta | None,
    now: datetime | None = None,
) -> datetime:
    """Return the oldest bucket that still proves a collector is alive.

    Bounds SQL queries for a scan's newest bucket so they avoid scanning all of
    ``event_metrics``. Derived from :func:`_freshness_horizon` so SQL filtering
    matches :func:`_outage_is_still_running`.
    """
    reference = to_utc(now) if now is not None else datetime.now(UTC)
    window = recent_window if recent_window is not None else RECENT_SIGNAL_WINDOW
    return reference - _freshness_horizon(scan_interval_to_timedelta(interval), window)


def latest_bucket_by_scan(
    rows: Iterable[tuple[uuid.UUID | None, datetime | None]],
) -> dict[uuid.UUID, datetime]:
    """Compute the newest collected bucket per scan config for ``scan_latest_bucket``.

    Shared by the Anomalies page and sidebar badge so both measure scan liveness
    identically. Takes the max across all scopes of a scan so per-event rows
    running ahead of per-type rollups still prove the collector is alive.
    """
    latest: dict[uuid.UUID, datetime] = {}
    for scan_config_id, bucket in rows:
        if scan_config_id is None or bucket is None:
            continue
        current = latest.get(scan_config_id)
        if current is None or to_utc(bucket) > to_utc(current):
            latest[scan_config_id] = bucket
    return latest


def _outage_is_still_running(
    *,
    anomaly_actual_count: float | None,
    anomaly_expected_count: float | None = None,
    scan_latest_bucket: datetime | None,
    cutoff: datetime,
) -> bool:
    """Return whether a persisted zero-actual outage anchor is still ongoing.

    Called by :func:`classify_signal_state` once the scope has no newer bucket.
    For scan-backed count scopes (matching ``_collapse_outage_runs``), requires:
    - ``anomaly_actual_count == 0`` (single onset anchor, never re-emitted).
    - ``scan_latest_bucket`` within ``cutoff`` (collector is still alive).
    - ``anomaly_expected_count > 0`` (stops 0-vs-0 rows staying open forever).

    Asymmetric ``None``: missing ``anomaly_actual_count`` or
    ``scan_latest_bucket`` returns ``False`` (excluding catalog ``metric``
    scopes), while missing ``anomaly_expected_count`` is ignored so callers
    without it never close a live outage.
    """
    if anomaly_actual_count is None or anomaly_actual_count > 0:
        return False
    if anomaly_expected_count is not None and anomaly_expected_count <= 0:
        return False
    if scan_latest_bucket is None:
        return False
    return _bucket_is_recent(scan_latest_bucket, cutoff)


def classify_signal_state(
    *,
    anomaly_bucket: datetime,
    latest_metric_bucket: datetime | None,
    now: datetime | None = None,
    interval: timedelta | None = None,
    recent_window: timedelta | None = None,
    anomaly_actual_count: float | None = None,
    anomaly_expected_count: float | None = None,
    scan_latest_bucket: datetime | None = None,
    emission_lag: timedelta = timedelta(0),
) -> str | None:
    """Classify one anomaly as ``"latest_scan"``, ``"recent"``, or closed (``None``).

    Single classifier shared by UI surfaces and ``worker.tasks.metrics.signals``
    so display and alerting agree on open signals.

    - ``emission_lag`` shifts ``latest_metric_bucket`` back by the settling
      withhold so the alert path can reach ``"latest_scan"`` on emitting scopes
      (display paths pass 0).
    - ``anomaly_actual_count``, ``anomaly_expected_count``, and
      ``scan_latest_bucket`` feed :func:`_outage_is_still_running` for
      scan-backed count scopes (omitted for catalog ``metric`` scopes).
    """
    # No stored metric values means there is no live scan to anchor recency on, so
    # there is nothing to keep open — treat the signal as closed.
    if latest_metric_bucket is None:
        return None

    reference = to_utc(now) if now is not None else datetime.now(UTC)
    # Without a per-project override, use the default 24h window.
    window = recent_window if recent_window is not None else RECENT_SIGNAL_WINDOW
    horizon = _freshness_horizon(interval, window)

    if to_utc(anomaly_bucket) >= to_utc(latest_metric_bucket) - emission_lag:
        latest_scan_cutoff = reference - horizon
        if _bucket_is_recent(anomaly_bucket, latest_scan_cutoff):
            return "latest_scan"
        # An outage that never recovered has no fresher row to be judged on: its
        # anchor was announced once, at onset, and deliberately never re-emitted.
        # Re-check it against the series instead of its own age — the scope's
        # newest data point is still that zero, so the incident is still running
        # and "latest_scan" is still literally true.
        if _outage_is_still_running(
            anomaly_actual_count=anomaly_actual_count,
            anomaly_expected_count=anomaly_expected_count,
            scan_latest_bucket=scan_latest_bucket,
            cutoff=latest_scan_cutoff,
        ):
            return "latest_scan"
        # A stopped scan's final anomaly still tops max(bucket) but is stale in
        # wall-clock terms; fall through to the recent-window / closed checks.

    # Uses the same ``horizon`` because settling withholds the newest bucket(s)
    # from emission, so live emitting scopes land here and a bare 24h cutoff
    # would close every daily or weekly signal.
    recent_cutoff = reference - horizon
    if _bucket_is_recent(anomaly_bucket, recent_cutoff):
        return "recent"

    return None


def _bucket_is_recent(bucket: datetime, cutoff: datetime) -> bool:
    """Compare SQLite and PostgreSQL buckets as UTC instants."""
    return to_utc(bucket) >= to_utc(cutoff)


class _MonitorState(Protocol):
    is_active: bool
    last_anomaly_bucket: datetime | None
    last_notified_at: datetime | None


# Resolves the grid one alert state's series is scored on (its scan config's
# interval, or a catalog metric's own grid), or None when it has none.
# Typed on ``Any`` because callers hand in their concrete ORM row type, which a
# callable parameterised on the protocol would not accept (contravariance).
MonitorStateInterval = Callable[[Any], timedelta | None]


@dataclass(frozen=True)
class MonitorRollup:
    status: str  # "firing" | "warning" | "healthy"
    active_scope_count: int
    firing_scope_count: int
    last_anomaly_at: datetime | None
    last_notified_at: datetime | None


def firing_monitor_states[StateT: _MonitorState](
    states: Sequence[StateT],
    *,
    now: datetime,
    interval_of: MonitorStateInterval | None = None,
) -> list[StateT]:
    """The states ``summarize_monitor_states`` counts as firing, themselves.

    Split out so the monitor detail can LIST the scopes firing now by
    the very rule that produced its ``firing_scope_count`` — a second copy of
    the horizon test is how the count and the list would come to disagree.
    """
    return [
        state
        for state in states
        if state.is_active
        and state.last_anomaly_bucket is not None
        and _bucket_is_recent(
            state.last_anomaly_bucket,
            now
            - _freshness_horizon(
                interval_of(state) if interval_of is not None else None,
                RECENT_SIGNAL_WINDOW,
            ),
        )
    ]


def summarize_monitor_states(
    states: Sequence[_MonitorState],
    *,
    now: datetime,
    interval_of: MonitorStateInterval | None = None,
) -> MonitorRollup:
    """Roll a rule's per-scope alert states into ``firing``, ``warning``, or ``healthy``.

    - ``firing``: at least one active scope within ``max(24h, 3 * interval)``.
    - ``warning``: active scopes exist, none within the horizon.
    - ``healthy``: no active scopes.

    Ignores per-project ``recent_signal_window_hours``, as alert dispatch does except
    for demo projects, where ``_alert_recent_window`` can widen the window past 24h.
    Resolves each state's grid via ``interval_of`` and falls back to 24h.
    Does not run ``_outage_is_still_running`` because ``AlertRuleState`` stores
    only onset ``last_anomaly_bucket``, so long outages past the horizon read
    ``warning`` while dispatch still holds them active.
    """
    active = [state for state in states if state.is_active]
    firing = firing_monitor_states(states, now=now, interval_of=interval_of)
    if firing:
        status = "firing"
    elif active:
        status = "warning"
    else:
        status = "healthy"

    last_anomaly_at = max(
        (state.last_anomaly_bucket for state in states if state.last_anomaly_bucket is not None),
        default=None,
    )
    last_notified_at = max(
        (state.last_notified_at for state in states if state.last_notified_at is not None),
        default=None,
    )
    return MonitorRollup(
        status=status,
        active_scope_count=len(active),
        firing_scope_count=len(firing),
        last_anomaly_at=last_anomaly_at,
        last_notified_at=last_notified_at,
    )
