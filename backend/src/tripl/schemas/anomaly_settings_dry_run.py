"""Request and response shapes of the detector settings dry run (tripl-1m41).

``POST .../anomaly-settings/dry-runs`` scores the last 1, 2 or 4 weeks once under
the saved settings and once under a draft, and the job it returns is polled until
it reaches a final status. The draft is validated like a real save and never
saved. The counts are "what the Anomalies page would show for this period, as of
now": not a count of alerts that were or would have been sent.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from tripl.models.domain_enums import AnomalyDryRunStatus, MetricScopeType, SignalVerdict
from tripl.schemas.project_anomaly_settings import AnomalySettingsDraft

DryRunChange = Literal["appeared", "disappeared"]
# A signal's stored verdict, or "none" for one nobody judged.
DryRunVerdictFilter = Literal["expected", "tracking_bug", "false_positive", "real_issue", "none"]


class AnomalySettingsDryRunRequest(BaseModel):
    """The draft to try, over the window and the per-scope overrides to apply."""

    draft: AnomalySettingsDraft
    weeks: Literal[1, 2, 4] = 2
    # Score both sides without the stored per-scope overrides (the false-positive
    # ratchet). Off, the overrides apply to both sides.
    ignore_overrides: bool = False


class DryRunKnobs(BaseModel):
    """The detector knobs one side of a dry run was scored with."""

    sigma_threshold: float
    min_expected_count: int
    baseline_window_buckets: int
    min_history_buckets: int
    detect_project_total: bool
    detect_event_types: bool
    detect_events: bool
    detect_metrics: bool


class DryRunScopeTypeCounts(BaseModel):
    """Flagged buckets of one scope type on each side, and what changed.

    Signals inside a planned event's window are not counted here; they are
    counted under ``planned`` in the summary.
    """

    saved: int = 0
    draft: int = 0
    appeared: int = 0
    disappeared: int = 0


class DryRunVerdictTally(BaseModel):
    """Stored verdicts on the signals of one list; ``none`` is the unjudged."""

    expected: int = 0
    tracking_bug: int = 0
    false_positive: int = 0
    real_issue: int = 0
    none: int = 0


class DryRunVerdicts(BaseModel):
    appeared: DryRunVerdictTally = Field(default_factory=DryRunVerdictTally)
    disappeared: DryRunVerdictTally = Field(default_factory=DryRunVerdictTally)


class DryRunHistoryShort(BaseModel):
    """A scan whose stored history starts after the minimum the window needs."""

    scan_config_id: uuid.UUID
    scan_config_name: str
    first_bucket: datetime | None = None
    needed_from: datetime


class AnomalySettingsDryRunSummary(BaseModel):
    weeks: int
    window_start: datetime
    window_end: datetime
    ignore_overrides: bool
    # Flagged buckets (planned ones excluded) under each side, over the scopes scored.
    signals_saved: int
    signals_draft: int
    appeared: int
    disappeared: int
    by_scope_type: dict[str, DryRunScopeTypeCounts]
    planned: DryRunScopeTypeCounts
    verdicts: DryRunVerdicts
    scopes_total: int
    scopes_scored: int
    # Scopes the run did not reach. Never counted as "no change".
    scopes_unscored: int
    # "time_budget" or "cancelled" when the run stopped before every scope.
    partial_reason: str | None = None
    # Differing signals beyond the stored list (counts above stay complete).
    signals_truncated: int
    # Stored detector rows in the window: a reference, mixing past settings.
    stored_signals_reference: int
    history_short: list[DryRunHistoryShort] = Field(default_factory=list)


class AnomalySettingsDryRunJobResponse(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    status: AnomalyDryRunStatus
    weeks: int
    ignore_overrides: bool
    window_start: datetime
    window_end: datetime
    saved_settings: DryRunKnobs
    draft_settings: DryRunKnobs
    scopes_total: int
    scopes_done: int
    cancel_requested: bool
    # Runs ahead of this one across the instance (pending jobs only; else 0).
    queue_position: int
    # The saved settings or the per-scope overrides changed since the snapshot.
    stale: bool
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    result_summary: AnomalySettingsDryRunSummary | None = None
    error_message: str | None = None


class AnomalySettingsDryRunSignal(BaseModel):
    change: DryRunChange
    scan_config_id: uuid.UUID | None = None
    scope_type: MetricScopeType
    scope_ref: str
    scope_name: str | None = None
    bucket: datetime
    direction: str
    actual_count: float
    expected_count: float
    z_score: float
    detector_kind: str
    # Inside a planned event's window: shown muted, not counted in the headline.
    planned: bool
    planned_event_id: uuid.UUID | None = None
    verdict: SignalVerdict | None = None


class AnomalySettingsDryRunSignalPage(BaseModel):
    items: list[AnomalySettingsDryRunSignal]
    # Signals matching the filters, across all pages.
    total: int
    next_cursor: str | None = None
