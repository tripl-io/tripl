import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from tripl.models.domain_enums import (
    AlertInboxStatus,
    AnomalyDirection,
    DistributionDriftBand,
    MetricScopeType,
    ReleaseComparabilityReason,
    ReleaseRegressionKind,
    ScanInterval,
    SignalExpectedReason,
    SignalVerdict,
)
from tripl.models.project_anomaly_settings import DEFAULT_SIGMA_THRESHOLD
from tripl.schemas.alert_owner import AlertOwnerRef

SignalVerdictSource = Literal["signal", "incident"]
# Why a scored bucket outside its band carries no anomaly: the series is sparse
# and a low or empty bucket is ordinary for it, or the bucket is no larger than
# the bursts the series usually produces.
UnflaggedReason = Literal["sparse_low", "usual_burst"]


class SignalVerdictInfo(BaseModel):
    """Classification of a signal from a verdict row or its routed incident.

    ``source`` is ``signal`` for an explicit verdict or ``incident`` when
    derived from the incident status (``acknowledged`` maps to ``real_issue``,
    ``resolved`` to ``expected``, ``false_positive`` to ``false_positive``).
    On a routed signal, an explicit verdict counts only while the incident's status
    agrees with it, or if it was set before routing and nobody has acted on the
    incident yet.
    """

    verdict: SignalVerdict
    expected_reason: SignalExpectedReason | None = None
    note: str | None = None
    author_name: str | None = None
    # When the verdict was last set.
    created_at: datetime | None = None
    source: SignalVerdictSource


class SignalIncidentBrief(BaseModel):
    """The inbox incident a signal was routed into, for a status chip + link."""

    id: uuid.UUID
    status: AlertInboxStatus


class EventMetricPoint(BaseModel):
    bucket: datetime
    count: int
    expected_count: float | None = None
    # The floored "effective" stddev the detector used for this flagged bucket, not
    # the raw one, so a flagged point sits outside the band the UI draws
    # (expected ± sigma_threshold * stddev). Set only on buckets with an anomaly
    # row; the band on other scored buckets comes from ``baseline_stddev``.
    # Falls back to the raw stored stddev when no effective one is stored.
    stddev: float | None = None
    # Which detector path flagged this bucket ("phase" | "rolling" | "trend" |
    # "fractional"); null on non-anomaly buckets. Advisory metadata for the UI.
    detector_kind: str | None = None
    is_anomaly: bool = False
    anomaly_direction: AnomalyDirection | None = None
    z_score: float | None = None
    # Verdict for this flagged bucket on drilldown routes. Omitted when ``None``.
    verdict: SignalVerdictInfo | None = Field(default=None, exclude_if=lambda value: value is None)
    # Planned event expecting this flagged bucket. Omitted when ``None``.
    planned_event_id: uuid.UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    # Per-bucket baseline expectation and floored effective stddev on drilldown
    # routes, omitted when ``None`` (unscored buckets or non-drilldown routes).
    # On flagged buckets, ``expected_count`` and ``stddev`` stay authoritative.
    baseline_expected: float | None = Field(default=None, exclude_if=lambda value: value is None)
    baseline_stddev: float | None = Field(default=None, exclude_if=lambda value: value is None)
    # Why an out-of-band bucket was left unflagged (``sparse_low`` or
    # ``usual_burst``). Present only with a baseline; omitted when ``None``.
    unflagged_reason: UnflaggedReason | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class PlatformParityAnomaly(BaseModel):
    bucket: datetime
    actual_share: float
    expected_share: float
    stddev: float
    z_score: float
    direction: AnomalyDirection


AttributionStatus = Literal["ready", "no_breakdown_columns", "not_computed"]


class AttributionValue(BaseModel):
    """One breakdown value's contribution to a signal delta.

    ``delta`` is ``actual - expected`` using the value's baseline share.
    ``share`` is ``delta`` divided by the total signal delta (negative when
    moving against the overall change).
    """

    value: str
    delta: float
    expected: float
    actual: float
    share: float


class AttributionColumn(BaseModel):
    """One breakdown column's split: its top values and the part of the change
    they explain (0..1)."""

    column: str
    explained_share: float
    values: list[AttributionValue] = Field(default_factory=list)


class AttributionRelease(BaseModel):
    """A release that crossed the activation gate shortly before the signal."""

    version: str
    previous_version: str | None = None
    # The release's share of traffic at the flagged bucket, 0..1.
    share: float
    # The bucket the release activated in.
    reached_at: datetime


class SignalAttribution(BaseModel):
    """Why the signal changed, computed and stored when it was detected."""

    delta: float
    columns: list[AttributionColumn] = Field(default_factory=list)
    release: AttributionRelease | None = None
    # The one-liners alerts carry too, e.g. "92% of the drop comes from
    # platform = ios (−3,120 of −3,390)" and "Release 4.12 reached 38% of
    # traffic 3h before the drop". NULL when there is nothing to say.
    headline: str | None = None
    release_line: str | None = None
    computed_at: datetime | None = None


class AnomalyAttributionResponse(BaseModel):
    """``GET /projects/{slug}/anomalies/{anomaly_id}/attribution``."""

    anomaly_id: uuid.UUID
    scan_config_id: uuid.UUID | None = None
    attribution_status: AttributionStatus
    attribution: SignalAttribution | None = None


class MetricSignalResponse(BaseModel):
    # NULL for ``metric``-scope signals (catalog MetricDefinition series are
    # project-global and not tied to a single scan config).
    scan_config_id: uuid.UUID | None = None
    scope_type: MetricScopeType
    scope_ref: str
    state: str
    event_id: uuid.UUID | None = None
    event_type_id: uuid.UUID | None = None
    bucket: datetime
    actual_count: float
    expected_count: float
    stddev: float
    z_score: float
    direction: AnomalyDirection
    # Relative magnitude vs expectation, finite (zero-baseline moves cap at
    # ``signal_magnitude.MAX_RELATIVE_EFFECT`` so JSON never encodes ``inf`` as
    # null). Server-computed because only the server knows count-shaped series.
    # ``None`` only when not computed on a path.
    relative_effect: float | None = None
    # Resolved display name for the scope (event, event type, or catalog
    # metric). ``None`` for ``project_total`` or deleted entities; clients must
    # not fall back to ``scope_ref``.
    scope_name: str | None = None
    # True for child scopes folded under a co-firing ``project_total`` incident.
    # Present on the expanded list only; the collapsed list drops them.
    incident_child: bool = False
    # Display unit for a ``metric`` scope (such as ``"%"`` or ``"ms"``), or ``None``.
    unit: str | None = None
    # When the detector wrote this anomaly (distinct from ``bucket`` start).
    detected_at: datetime | None = None
    # Routed inbox incident and status, filled post-cache on the expanded list.
    # Both ``None`` when no rule delivered this signal.
    incident_id: uuid.UUID | None = None
    incident_status: AlertInboxStatus | None = None
    # Direct triage state for unrouted signals (filled post-cache). ``muted``
    # is the live flag; read ``muted_until`` with ``muted`` because ``None``
    # means either unmuted or indefinite. ``hidden`` is true when muted or
    # expected (collapsed lists drop hidden signals).
    acknowledged_at: datetime | None = None
    muted: bool = False
    muted_until: datetime | None = None
    expected: bool = False
    expected_note: str | None = None
    hidden: bool = False
    # Signal verdict and routed incident summary, filled post-cache. The sidebar
    # badge and ``needs_verdict`` count only significant, non-hidden signals whose
    # ``verdict`` is ``None``. ``acknowledged_at`` is not a verdict: an
    # acknowledged signal still counts.
    verdict: SignalVerdictInfo | None = None
    incident: SignalIncidentBrief | None = None
    # Stored anomaly row id for lazy attribution lookups, or ``None``.
    anomaly_id: uuid.UUID | None = None
    # Contribution breakdown stored at detection time (filled post-cache).
    # ``attribution_status`` explains a ``None`` value: ``no_breakdown_columns``
    # (app-version excluded) or ``not_computed``.
    attribution: SignalAttribution | None = None
    attribution_status: AttributionStatus = "not_computed"
    # Owners of the signal's event type or catalog metric, filled post-cache on
    # the expanded list and drilldown ``latest_signal``.
    owners: list[AlertOwnerRef] = Field(default_factory=list)


class SeasonalityCell(BaseModel):
    """One cell of the 7x24 weekday-by-hour seasonality heatmap.

    ``weekday`` uses Monday=0 through Sunday=6. ``count`` is total volume in
    that slot, and ``anomaly_count`` is the number of anomalies in that slot.
    """

    weekday: int
    hour: int
    count: int
    anomaly_count: int


class SeasonalityHeatmapResponse(BaseModel):
    scan_config_id: uuid.UUID
    scope_type: MetricScopeType
    scope_ref: str
    cells: list[SeasonalityCell]
    max_count: int
    total_count: int
    #: Source scan interval and whether it resolves individual hours (1h or
    #: finer). Coarser intervals leave most hour columns structurally empty, so
    #: clients render weekday totals only when ``hourly_resolution`` is false.
    interval: str
    hourly_resolution: bool


class BreakdownTimelinePoint(BaseModel):
    bucket: datetime
    count: int


class BreakdownTimelineResponse(BaseModel):
    scan_config_id: uuid.UUID
    scope_type: MetricScopeType
    scope_ref: str
    breakdown_column: str
    breakdown_value: str
    is_other: bool
    interval: ScanInterval | None
    data: list[BreakdownTimelinePoint]


class ForecastPoint(BaseModel):
    """One-step-ahead expected value emitted alongside the historical series.

    `bucket` is the timestamp of the bucket *being forecast* (i.e. one
    interval past the last actual point). `expected_count` and `stddev` come
    from the same STL/MSTL decomposition used for anomaly detection.
    """

    bucket: datetime
    expected_count: float
    stddev: float


class EventMetricsResponse(BaseModel):
    scope: str
    scan_config_id: uuid.UUID | None = None
    # Display name of the scan config the series is scoped to. Project-total and
    # events-total series chart ONE scan config, because summing scans
    # double-counts events that two of them collected. The UI must name the scan:
    # it may cover only part of the project.
    scan_config_name: str | None = None
    event_id: uuid.UUID | None = None
    event_type_id: uuid.UUID | None = None
    interval: ScanInterval | None = None
    latest_signal: MetricSignalResponse | None = None
    # Sigma multiplier for the confidence band, resolved from
    # ``ProjectAnomalySettings`` plus any per-scope override (never from
    # ``ScanConfig.sigma_threshold``). Every route that returns points must fill
    # it: the default would claim a threshold the project may not use.
    sigma_threshold: float = DEFAULT_SIGMA_THRESHOLD
    # Latest completed collection time and earliest next scheduled run
    # (``collection_schedule.scan_config_collection_schedule``). Backoff or a
    # running job can still defer that run. ``last_collected_at`` is ``None`` before
    # the first completed collection. ``next_collection_at`` is ``None`` when the scan
    # has no interval or no time column. Only drilldown routes fill these two.
    last_collected_at: datetime | None = None
    next_collection_at: datetime | None = None
    # The Events tab's series only (``scope == "events_total"``): its volume over
    # the 7 days ending at the requested upper bound (or now) and the 7 before,
    # independent of the chart's range, for "612K in 7d · +4% vs prior week".
    # NULL on every other scope.
    week_total: int | None = None
    prior_week_total: int | None = None
    data: list[EventMetricPoint]
    forecast: list[ForecastPoint] = []


class EventMetricBreakdownSeries(BaseModel):
    breakdown_value: str
    is_other: bool = False
    total_count: int
    data: list[EventMetricPoint]
    parity_anomalies: list[PlatformParityAnomaly] = []


class EventMetricBreakdownsResponse(BaseModel):
    event_id: uuid.UUID
    scan_config_id: uuid.UUID | None = None
    interval: ScanInterval | None = None
    columns: list[str]
    selected_column: str | None = None
    series: list[EventMetricBreakdownSeries]


class AppVersionInfo(BaseModel):
    version: str
    is_other: bool = False
    is_latest: bool = False
    # True once the release takes a real share of traffic (activation gate),
    # distinguishing an active release from a merely "newest seen" dev build.
    is_active: bool = False


class AppVersionMetricSeries(BaseModel):
    version: str
    is_other: bool = False
    is_latest: bool = False
    is_active: bool = False
    total_count: int
    data: list[EventMetricPoint]


class AppVersionSeriesResponse(BaseModel):
    scan_config_id: uuid.UUID
    scope_type: MetricScopeType
    scope_ref: str
    event_id: uuid.UUID | None = None
    event_type_id: uuid.UUID | None = None
    app_version_column: str | None = None
    interval: ScanInterval | None = None
    latest_version: str | None = None
    # See EventMetricsResponse.sigma_threshold — the confidence-band multiplier.
    sigma_threshold: float = DEFAULT_SIGMA_THRESHOLD
    versions: list[AppVersionInfo]
    series: list[AppVersionMetricSeries]


class AppVersionAdoptionResponse(AppVersionSeriesResponse):
    totals: list[BreakdownTimelinePoint]


class ReleaseRegressionItem(BaseModel):
    """One event (or event type) that regressed in the latest active release."""

    scope_type: MetricScopeType
    scope_ref: str
    scope_name: str
    event_id: uuid.UUID | None = None
    event_type_id: uuid.UUID | None = None
    kind: ReleaseRegressionKind
    version: str
    previous_version: str
    observed_count: int
    expected_count: float
    ratio: float
    share_prev: float
    share_new: float
    release_share: float
    window_from: datetime
    window_to: datetime


class ReleaseComparabilityItem(BaseModel):
    """Whether a detection pass could judge the latest release.

    An empty ``items`` list means a clean release only when ``comparable`` is
    true. ``version`` and ``previous_version`` are the pair the items compare.
    When ``handed_over`` is true, the newest release is still ramping with no
    findings, so the pair is its predecessor's comparison.
    ``latest_active_version`` and ``latest_release_share`` describe the newest one.
    """

    scope_type: MetricScopeType
    comparable: bool
    reason: ReleaseComparabilityReason
    version: str | None = None
    previous_version: str | None = None
    latest_active_version: str | None = None
    latest_release_share: float | None = None
    handed_over: bool
    emerging_share: float
    max_emerging_share: float


class ReleaseRegressionsResponse(BaseModel):
    scan_config_id: uuid.UUID
    app_version_column: str | None = None
    # The newest active release, from the verdicts' ``latest_active_version``:
    # the release the By-version chart names latest, also while the items
    # describe its predecessor during a hand-over.
    latest_version: str | None = None
    # One entry per scope the scan evaluated (filtered by the ``scope_type``
    # query parameter when one is given). Empty means no pass has run.
    comparability: list[ReleaseComparabilityItem]
    items: list[ReleaseRegressionItem]


class PlatformPresenceRow(BaseModel):
    """One event and the platform values it has stored breakdown data for."""

    event_id: uuid.UUID
    event_name: str
    present_platforms: list[str]


class PlatformPresenceResponse(BaseModel):
    """Per-event platform presence matrix on the scan's ``platform_column``.

    Empty when ``platform_column`` is unset.
    """

    scan_config_id: uuid.UUID
    platform_column: str | None = None
    platforms: list[str]
    items: list[PlatformPresenceRow]


class TopMoverItem(BaseModel):
    """One breakdown value contributing to an anomaly."""

    breakdown_column: str
    breakdown_value: str
    is_other: bool
    actual_count: float
    expected_count: float
    stddev: float
    z_score: float
    direction: AnomalyDirection


class DistributionDriftTopMover(BaseModel):
    value: str
    baseline_share: float
    current_share: float
    contribution: float


class DistributionDriftPoint(BaseModel):
    id: uuid.UUID
    scan_config_id: uuid.UUID
    event_type_id: uuid.UUID | None = None
    field_name: str
    bucket: datetime
    psi: float
    band: DistributionDriftBand
    baseline_total: int
    current_total: int
    top_movers: list[DistributionDriftTopMover]


class DistributionDriftsResponse(BaseModel):
    scope: str
    scan_config_id: uuid.UUID | None = None
    event_type_id: uuid.UUID | None = None
    fields: list[str]
    data: list[DistributionDriftPoint]


class EventWindowMetricsRequest(BaseModel):
    event_ids: list[uuid.UUID]
    time_from: datetime | None = None
    time_to: datetime | None = None


class ActiveSignalsQuery(BaseModel):
    event_ids: list[uuid.UUID] = []


class SignalTriageScope(BaseModel):
    """Key identifying a signal for triage or verdict writes.

    ``scan_config_id`` is ``None`` for catalog ``metric`` scopes and required
    otherwise. ``bucket`` pins the specific signal (and lets mute reject
    signals already routed to an inbox incident).
    """

    scan_config_id: uuid.UUID | None = None
    scope_type: MetricScopeType
    scope_ref: str = Field(min_length=1, max_length=64)
    bucket: datetime


SignalMuteDuration = Literal["24h", "7d", "until_unmuted"]


class SignalMuteRequest(SignalTriageScope):
    duration: SignalMuteDuration


class SignalTriageState(BaseModel):
    """The triage fields of one signal after a write, as the list would show them."""

    acknowledged_at: datetime | None = None
    muted: bool = False
    muted_until: datetime | None = None
    expected: bool = False
    expected_note: str | None = None
    hidden: bool = False


class SignalVerdictRequest(SignalTriageScope):
    """Payload to record a verdict on a signal.

    ``expected_reason`` is valid only when ``verdict`` is ``expected``.
    ``note`` is optional on every verdict and becomes the chart annotation text
    for ``expected`` verdicts.
    """

    verdict: SignalVerdict
    expected_reason: SignalExpectedReason | None = None
    note: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _reason_only_on_expected(self) -> SignalVerdictRequest:
        if self.expected_reason is not None and self.verdict != SignalVerdict.expected:
            raise ValueError("expected_reason is only valid with the 'expected' verdict")
        return self


class SignalVerdictResponse(SignalTriageState):
    """The signal's triage fields, verdict and incident after a verdict write."""

    verdict: SignalVerdictInfo | None = None
    incident: SignalIncidentBrief | None = None


class SignalVerdictCountsResponse(BaseModel):
    """Verdict breakdown across open signals in the project.

    ``needs_verdict`` counts signals that have no verdict, are not hidden and
    have a ``relative_effect`` of at least 0.5. The other four count signals by
    verdict, set on the signal itself or derived from its routed incident.
    """

    needs_verdict: int = 0
    expected: int = 0
    tracking_bug: int = 0
    false_positive: int = 0
    real_issue: int = 0


class SignalVerdictTally(BaseModel):
    """Verdict rows counted per kind."""

    expected: int = 0
    tracking_bug: int = 0
    false_positive: int = 0
    real_issue: int = 0


class SignalVerdictScopeSummary(BaseModel):
    """One scope's verdict summary over the requested window.

    ``precision`` is ``real_issue / (real_issue + false_positive)`` or ``None``
    when neither exists. ``scope_name`` is ``None`` if deleted, and
    ``scan_config_id`` is ``None`` for catalog metric scopes.
    """

    scan_config_id: uuid.UUID | None = None
    scope_type: MetricScopeType
    scope_ref: str
    scope_name: str | None = None
    total: int
    counts: SignalVerdictTally
    precision: float | None = None


class SignalVerdictSummaryResponse(BaseModel):
    """Verdict summary and precision over signals with buckets in ``[since, until]``.

    Counts explicit signal verdict rows only (not incident-only statuses).
    ``scopes`` is ordered worst-first and capped at ``scope_limit``;
    ``scopes_total`` gives the uncapped scope count.
    """

    since: datetime
    until: datetime
    days: int
    total: int
    counts: SignalVerdictTally
    precision: float | None = None
    scopes: list[SignalVerdictScopeSummary]
    scopes_total: int


class LabelledSignalRow(BaseModel):
    """One labelled signal row for verdict export.

    ``direction``, ``actual_value``, ``expected_value`` and ``z_score`` are the
    detector's current values, which re-scoring can change after the verdict.
    They are null when the bucket is no longer stored as an anomaly.
    """

    id: uuid.UUID
    scan_config_id: uuid.UUID | None = None
    scope_type: MetricScopeType
    scope_ref: str
    scope_name: str | None = None
    bucket: datetime
    direction: AnomalyDirection | None = None
    actual_value: float | None = None
    expected_value: float | None = None
    z_score: float | None = None
    verdict: SignalVerdict
    expected_reason: SignalExpectedReason | None = None
    decided_at: datetime


class LabelledSignalListResponse(BaseModel):
    items: list[LabelledSignalRow]
    total: int
    # Opaque keyset cursor for the next page, ``None`` on the last page. Always
    # sent, like ``AlertDeliveryListResponse.next_cursor``.
    next_cursor: str | None


# Longest batch ``POST /anomalies/signals/series`` accepts. The Anomalies page
# sends the rows it renders, so keep this above a flooded project's open signals.
SIGNAL_SERIES_MAX_SCOPES = 500


class SignalSeriesScope(BaseModel):
    """One open signal whose recent series a row sparkline draws."""

    scan_config_id: uuid.UUID
    scope_type: MetricScopeType
    scope_ref: str
    bucket: datetime


class SignalSeriesQuery(BaseModel):
    scopes: list[SignalSeriesScope] = Field(max_length=SIGNAL_SERIES_MAX_SCOPES)


class SignalSeriesResponse(BaseModel):
    """Up to 24 buckets around a signal: 19 before its ``bucket``, itself, 4 after.

    Gaps between stored buckets are zero-filled. Buckets before the first or
    after the last stored one are omitted.
    """

    scan_config_id: uuid.UUID
    scope_type: MetricScopeType
    scope_ref: str
    bucket: datetime
    interval: ScanInterval | None = None
    data: list[BreakdownTimelinePoint]


class EventWindowMetricsResponse(BaseModel):
    event_id: uuid.UUID
    scan_config_id: uuid.UUID | None = None
    interval: ScanInterval | None = None
    total_count: int
    data: list[EventMetricPoint]


class TopEventResponse(BaseModel):
    """One row of the Overview "Top events by volume" widget."""

    event_id: uuid.UUID
    name: str
    event_type_id: uuid.UUID
    total_count: int
    # The PROJECT's volume over the same window — identical on every row — so a
    # row can show its event's share without a second request. Counted
    # the project-total way (type-level rows only; see
    # ``metrics_service.get_top_events_by_volume``), so unmatched traffic is in
    # the denominator and the shares need not add up to 100%.
    window_total_count: int = 0


class OverviewKpiSeriesResponse(BaseModel):
    """Daily series for Overview KPI sparklines.

    Reports ``new_events`` created per day on the main branch. Other KPIs are
    omitted because they do not have historical daily snapshots.
    """

    days: int
    new_events: list[int]
