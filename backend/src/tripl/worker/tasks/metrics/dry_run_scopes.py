"""Pure helpers of the detector settings dry run (tripl-1m41).

Nothing here touches a session: the signal shape, the diff of two scorings of
one scope, scope ordering, the summary arithmetic and the JSON rows. The task in
:mod:`tripl.worker.tasks.metrics.dry_run` does the reading and the scoring and
feeds these.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from tripl.core.analyzers.anomaly_detector import (
    SCOPE_EVENT,
    SCOPE_EVENT_TYPE,
    SCOPE_METRIC,
    SCOPE_PROJECT_TOTAL,
    AnomalyDetectionSettings,
    DetectedAnomaly,
)
from tripl.core.bucketing import to_utc

# Differing signals kept on the job row. Counts stay complete past it.
MAX_STORED_SIGNALS = 5000

CHANGE_APPEARED = "appeared"
CHANGE_DISAPPEARED = "disappeared"

# Verdict tally keys: the four stored verdicts, and "none" for a signal nobody judged.
NO_VERDICT = "none"

# Busiest first across kinds: the project total, then the catalog metrics, then
# event types and events by their largest stored count.
_SCOPE_RANK = {
    SCOPE_PROJECT_TOTAL: 0,
    SCOPE_METRIC: 1,
    SCOPE_EVENT_TYPE: 2,
    SCOPE_EVENT: 3,
}


@dataclass(frozen=True)
class DryRunSignal:
    """One flagged bucket of one scope, as one side scored it."""

    scan_config_id: uuid.UUID | None
    scope_type: str
    scope_ref: str
    bucket: datetime
    direction: str
    actual_count: float
    expected_count: float
    z_score: float
    detector_kind: str


@dataclass(frozen=True)
class ScopeSignalDiff:
    """What changed for one scope between the saved and the draft settings."""

    saved: int
    draft: int
    appeared: list[DryRunSignal]
    disappeared: list[DryRunSignal]


def knob_settings(knobs: Mapping[str, Any]) -> AnomalyDetectionSettings:
    """The detector settings a snapshot of the v1 knobs describes."""
    return AnomalyDetectionSettings(
        baseline_window_buckets=int(knobs["baseline_window_buckets"]),
        min_history_buckets=int(knobs["min_history_buckets"]),
        sigma_threshold=float(knobs["sigma_threshold"]),
        min_expected_count=float(knobs["min_expected_count"]),
    )


# The detect_* toggle that governs each scope type.
_TOGGLE = {
    SCOPE_PROJECT_TOTAL: "detect_project_total",
    SCOPE_EVENT_TYPE: "detect_event_types",
    SCOPE_EVENT: "detect_events",
    SCOPE_METRIC: "detect_metrics",
}


def scope_enabled(knobs: Mapping[str, Any], scope_type: str) -> bool:
    """Whether a side scores this scope type at all; off means no signals from it."""
    return bool(knobs.get(_TOGGLE[scope_type], True))


def scope_sort_key(scope_type: str, weight: float, scope_ref: str) -> tuple[int, float, str]:
    return (_SCOPE_RANK.get(scope_type, len(_SCOPE_RANK)), -weight, scope_ref)


def signals_of(
    anomalies: Iterable[DetectedAnomaly],
    *,
    scan_config_id: uuid.UUID | None,
    scope_type: str,
    scope_ref: str,
    window_start: datetime,
    window_end: datetime,
) -> dict[datetime, DryRunSignal]:
    """A scorer's anomalies as signals keyed by bucket, inside the window only.

    A catalog metric is scored from a start widened onto its own grid, so rows
    before the window are dropped here, the same way on both sides.
    """
    start, end = to_utc(window_start), to_utc(window_end)
    found: dict[datetime, DryRunSignal] = {}
    for anomaly in anomalies:
        bucket = to_utc(anomaly.bucket)
        if not start <= bucket < end:
            continue
        found[bucket] = DryRunSignal(
            scan_config_id=scan_config_id,
            scope_type=scope_type,
            scope_ref=scope_ref,
            bucket=bucket,
            direction=str(anomaly.direction),
            actual_count=float(anomaly.actual_count),
            expected_count=float(anomaly.expected_count),
            z_score=float(anomaly.z_score),
            detector_kind=str(anomaly.kind),
        )
    return found


def diff_scope(
    saved: Mapping[datetime, DryRunSignal], draft: Mapping[datetime, DryRunSignal]
) -> ScopeSignalDiff:
    """Signals only the draft flags (appeared) and only the saved settings flag."""
    return ScopeSignalDiff(
        saved=len(saved),
        draft=len(draft),
        appeared=[draft[bucket] for bucket in sorted(draft.keys() - saved.keys())],
        disappeared=[saved[bucket] for bucket in sorted(saved.keys() - draft.keys())],
    )


def signal_row(
    signal: DryRunSignal, *, change: str, planned_event_id: uuid.UUID | None, verdict: str | None
) -> dict[str, object]:
    """The JSON stored on the job row for one differing signal."""
    return {
        "change": change,
        "scan_config_id": str(signal.scan_config_id) if signal.scan_config_id else None,
        "scope_type": signal.scope_type,
        "scope_ref": signal.scope_ref,
        "bucket": to_utc(signal.bucket).isoformat(),
        "direction": signal.direction,
        "actual_count": signal.actual_count,
        "expected_count": signal.expected_count,
        "z_score": signal.z_score,
        "detector_kind": signal.detector_kind,
        "planned": planned_event_id is not None,
        "planned_event_id": str(planned_event_id) if planned_event_id else None,
        "verdict": verdict,
    }


def sort_rows(rows: Sequence[dict[str, object]]) -> list[dict[str, object]]:
    """Newest bucket first, then by scope: the order the list endpoint pages in."""
    return sorted(
        rows,
        key=lambda row: (
            str(row["bucket"]),
            str(row["scope_type"]),
            str(row["scope_ref"]),
            str(row["change"]),
        ),
        reverse=True,
    )


@dataclass
class SummaryBuilder:
    """Accumulates the counts of a run, one scored scope at a time."""

    scopes_total: int = 0
    scopes_scored: int = 0

    def __post_init__(self) -> None:
        self.by_scope_type: dict[str, dict[str, int]] = defaultdict(
            lambda: {"saved": 0, "draft": 0, "appeared": 0, "disappeared": 0}
        )
        self.planned: dict[str, int] = {"saved": 0, "draft": 0, "appeared": 0, "disappeared": 0}
        self.verdicts: dict[str, dict[str, int]] = {
            CHANGE_APPEARED: defaultdict(int),
            CHANGE_DISAPPEARED: defaultdict(int),
        }

    def add_scope(
        self,
        scope_type: str,
        *,
        saved_total: int,
        draft_total: int,
        saved_planned: int,
        draft_planned: int,
    ) -> None:
        """Count one scored scope's flagged buckets on each side."""
        row = self.by_scope_type[scope_type]
        row["saved"] += saved_total - saved_planned
        row["draft"] += draft_total - draft_planned
        self.planned["saved"] += saved_planned
        self.planned["draft"] += draft_planned
        self.scopes_scored += 1

    def add_change(
        self, scope_type: str, change: str, *, planned: bool, verdict: str | None
    ) -> None:
        if planned:
            self.planned[change] += 1
            return
        self.by_scope_type[scope_type][change] += 1
        self.verdicts[change][verdict or NO_VERDICT] += 1

    def build(
        self,
        *,
        weeks: int,
        window_start: datetime,
        window_end: datetime,
        ignore_overrides: bool,
        partial_reason: str | None,
        signals_truncated: int,
        stored_signals_reference: int,
        history_short: list[dict[str, object]],
    ) -> dict[str, object]:
        saved = sum(row["saved"] for row in self.by_scope_type.values())
        draft = sum(row["draft"] for row in self.by_scope_type.values())
        appeared = sum(row["appeared"] for row in self.by_scope_type.values())
        disappeared = sum(row["disappeared"] for row in self.by_scope_type.values())
        return {
            "weeks": weeks,
            "window_start": to_utc(window_start).isoformat(),
            "window_end": to_utc(window_end).isoformat(),
            "ignore_overrides": ignore_overrides,
            "signals_saved": saved,
            "signals_draft": draft,
            "appeared": appeared,
            "disappeared": disappeared,
            "by_scope_type": {
                key: dict(value) for key, value in sorted(self.by_scope_type.items())
            },
            "planned": dict(self.planned),
            "verdicts": {
                change: {key: counts[key] for key in sorted(counts)}
                for change, counts in self.verdicts.items()
            },
            "scopes_total": self.scopes_total,
            "scopes_scored": self.scopes_scored,
            "scopes_unscored": self.scopes_total - self.scopes_scored,
            "partial_reason": partial_reason,
            "signals_truncated": signals_truncated,
            "stored_signals_reference": stored_signals_reference,
            "history_short": history_short,
        }
