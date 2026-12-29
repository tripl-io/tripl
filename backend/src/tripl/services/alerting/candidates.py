"""Shared alert candidate loaders for live dispatch and rule simulation.

Each signal family has one query and mapping parameterized by :class:`LiveRows`
or :class:`ReplayRows`. Synchronous so workers call it directly and API
endpoints call it via ``AsyncSession.run_sync``; must not import
``core.analyzers.anomaly_detector`` (numpy, statsmodels). ``source_freshness``
is omitted because it is computed from live timestamps with no history to replay
(``worker.tasks.metrics.signals``).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import ColumnElement, and_, false, select
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased, lazyload

from tripl.alert_templates import (
    LIFECYCLE_KIND_SUCCESSOR_SILENT,
    LIFECYCLE_KIND_SUNSET_OVERDUE,
    trim_alert_text,
)
from tripl.alerting_matching import (
    SCOPE_DISTRIBUTION_DRIFT,
    SCOPE_LIFECYCLE,
    SCOPE_METRIC,
    SCOPE_PROPERTY_DRIFT,
    SCOPE_RELEASE_REGRESSION,
    SCOPE_SOURCE_FRESHNESS,
    SCOPE_VARIABLE_VALUE_DRIFT,
    AlertMatchCandidate,
    DistributionDriftAlertCandidate,
    DriftAlertCandidate,
    DriftSighting,
    SchemaDriftAlertCandidate,
    distribution_drift_scope_ref,
)
from tripl.alerting_property_drift import (
    active_property_drift_filters,
    property_drift_candidate,
    property_drift_scope_name,
)
from tripl.core.bucketing import optional_to_utc
from tripl.core.drift_activity import active_drift_clauses, retention_cutoff
from tripl.core.drift_ownership import (
    PROPERTY_DRIFT_SCANS,
    VALUE_DRIFT_SCANS,
    has_owner_clause,
    load_drift_owners,
    load_value_sightings,
)
from tripl.models.alert_delivery_item import trim_scope_name
from tripl.models.distribution_drift import DistributionDrift
from tripl.models.domain_enums import DistributionDriftBand, MetricScopeType
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.lifecycle_finding import LifecycleFinding
from tripl.models.metric_definition import MetricDefinition
from tripl.models.property_drift import PropertyDrift
from tripl.models.release_regression import ReleaseRegression
from tripl.models.scan_config import ScanConfig
from tripl.models.schema_drift import SchemaDrift
from tripl.models.variable import Variable
from tripl.models.variable_value_drift import VariableValueDrift, VariableValueDriftScan
from tripl.services.alerting.alerting_rendering import (
    SCOPE_SCHEMA_DRIFT,
    format_distribution_drift_sample,
)

type ScanOwnedDriftModel = type[SchemaDrift]


@dataclass(frozen=True)
class LiveRows:
    """The rows one scan's dispatch may alert on at ``now``."""

    project_id: uuid.UUID
    scan_config_id: uuid.UUID
    now: datetime
    # The one distribution bucket judged; None when the scan has no settled one.
    settled_drift_bucket: datetime | None

    def drift(self, model: ScanOwnedDriftModel) -> list[ColumnElement[bool]]:
        return [
            model.scan_config_id == self.scan_config_id,
            model.detected_at >= retention_cutoff(self.now),
        ]

    def owned_drift_window(self, seen_at: InstrumentedAttribute[datetime]) -> ColumnElement[bool]:
        return seen_at >= retention_cutoff(self.now)

    def distribution(self) -> list[ColumnElement[bool]]:
        if self.settled_drift_bucket is None:
            return [false()]
        return [
            DistributionDrift.scan_config_id == self.scan_config_id,
            DistributionDrift.bucket == self.settled_drift_bucket,
        ]

    def release_regression(self) -> list[ColumnElement[bool]]:
        # No time bound: the recalculation keeps only the current comparison's rows.
        return [ReleaseRegression.scan_config_id == self.scan_config_id]


@dataclass(frozen=True)
class ReplayRows:
    """The rows of the whole project that fell inside ``[window_from, window_to)``."""

    project_id: uuid.UUID
    window_from: datetime
    window_to: datetime
    now: datetime

    def _within(self, column: InstrumentedAttribute[datetime]) -> list[ColumnElement[bool]]:
        return [column >= self.window_from, column < self.window_to]

    def drift(self, model: ScanOwnedDriftModel) -> list[ColumnElement[bool]]:
        # Deleting a scan sets the column NULL, and live dispatch, which asks for
        # one config id, never sees such a row again. Without this the replay
        # would be louder than the pipeline it predicts.
        return [model.scan_config_id.is_not(None), *self._within(model.detected_at)]

    def owned_drift_window(self, seen_at: InstrumentedAttribute[datetime]) -> ColumnElement[bool]:
        return and_(*self._within(seen_at))

    def distribution(self) -> list[ColumnElement[bool]]:
        return self._within(DistributionDrift.bucket)

    def release_regression(self) -> list[ColumnElement[bool]]:
        # One row per (scan, scope, release), placed at the end of the window it
        # measured: a standing regression replays at most once where a live rule
        # re-sends it every cooldown, so for this family the replay is a lower bound.
        return self._within(ReleaseRegression.window_to)

    def lifecycle(self) -> list[ColumnElement[bool]]:
        # One row per finding, so a lower bound too.
        return self._within(LifecycleFinding.first_seen_at)


type CandidateRows = LiveRows | ReplayRows


def load_schema_drift_candidates(
    session: Session, rows: CandidateRows
) -> list[SchemaDriftAlertCandidate]:
    return [
        SchemaDriftAlertCandidate(
            id=drift.id,
            scan_config_id=drift.scan_config_id,
            scope_type=SCOPE_SCHEMA_DRIFT,
            scope_ref=str(drift.id),
            event_id=None,
            event_type_id=drift.event_type_id,
            bucket=drift.detected_at,
            direction="spike",
            actual_count=1,
            expected_count=0.0,
            drift_field=drift.field_name,
            drift_type=drift.drift_type,
            sample_value=trim_alert_text(drift.sample_value),
        )
        for drift in session.execute(
            select(SchemaDrift)
            .join(EventType, EventType.id == SchemaDrift.event_type_id)
            .where(
                EventType.project_id == rows.project_id,
                *rows.drift(SchemaDrift),
                *active_drift_clauses(SchemaDrift, rows.now),
            )
            .order_by(SchemaDrift.detected_at.desc())
        ).scalars()
    ]


def load_distribution_drift_candidates(
    session: Session, rows: CandidateRows
) -> list[DistributionDriftAlertCandidate]:
    """Significant band only: every scored bucket is stored, the quiet ones too.

    ``services/alerting/alerting_scope_readiness.load_scope_readiness`` mirrors the band
    clause: a row this query can never select must not count as readiness.
    """
    return [
        DistributionDriftAlertCandidate(
            id=drift.id,
            scan_config_id=drift.scan_config_id,
            scope_type=SCOPE_DISTRIBUTION_DRIFT,
            scope_ref=distribution_drift_scope_ref(
                drift.event_type_id or drift.scan_config_id, drift.field_name
            ),
            event_id=None,
            event_type_id=drift.event_type_id,
            bucket=drift.bucket,
            direction="spike",
            actual_count=drift.current_total,
            expected_count=float(drift.baseline_total),
            drift_field=drift.field_name,
            drift_type="distribution_shift",
            sample_value=format_distribution_drift_sample(drift),
        )
        for drift in session.execute(
            select(DistributionDrift)
            .join(ScanConfig, ScanConfig.id == DistributionDrift.scan_config_id)
            .where(
                ScanConfig.project_id == rows.project_id,
                DistributionDrift.band == DistributionDriftBand.significant.value,
                *rows.distribution(),
            )
            .order_by(DistributionDrift.bucket, DistributionDrift.field_name)
        ).scalars()
    ]


def load_release_regression_candidates(
    session: Session, rows: CandidateRows
) -> list[DriftAlertCandidate]:
    """Load release regressions with version, kind, and previous version on drift fields.

    Includes handed-over predecessor rows (``ReleaseComparability.handed_over``).
    Requires non-empty ``ScanConfig.app_version_column`` because stored
    regression rows outlive clearing that column.
    """
    return [
        DriftAlertCandidate(
            id=regression.id,
            scan_config_id=regression.scan_config_id,
            scope_type=SCOPE_RELEASE_REGRESSION,
            scope_ref=regression.scope_ref,
            event_id=regression.event_id,
            event_type_id=regression.event_type_id,
            bucket=regression.window_to,
            direction="drop",
            actual_count=regression.observed_count,
            expected_count=regression.expected_count,
            drift_field=regression.version,
            drift_type=regression.kind,
            sample_value=regression.previous_version,
            # Lets the message name the rollout overlap it measured, so
            # ``expected`` is not read as a raw count over the chart's range.
            window_from=regression.window_from,
        )
        for regression in session.execute(
            select(ReleaseRegression)
            .join(ScanConfig, ScanConfig.id == ReleaseRegression.scan_config_id)
            .where(
                ScanConfig.project_id == rows.project_id,
                ScanConfig.app_version_column.is_not(None),
                ScanConfig.app_version_column != "",
                *rows.release_regression(),
            )
            .order_by(ReleaseRegression.scope_ref)
        ).scalars()
    ]


def load_variable_value_drift_candidates(
    session: Session, rows: CandidateRows
) -> list[DriftAlertCandidate]:
    """Load one project-global candidate per active owned ``VariableValueDrift``.

    Anchored on the event so event filters apply; the variable is ``drift_field``.
    Every scan sees the same owned drifts so shared project-global rule state
    alerts once per drift and never closes early when another scan runs;
    ``owner_scan_config_ids`` lets scan-bound rules match only their own scans, and
    ``sightings`` lets them quote those scans' values. A scan that last saw the drift
    outside the window does not count, however recently another scan did.
    """
    seen_in_window = rows.owned_drift_window(VariableValueDriftScan.last_seen_at)
    found = session.execute(
        select(VariableValueDrift, Variable.name)
        .join(Variable, Variable.id == VariableValueDrift.variable_id)
        .where(
            VariableValueDrift.project_id == rows.project_id,
            Variable.excluded_from_scans.is_(False),
            has_owner_clause(VALUE_DRIFT_SCANS, VariableValueDrift.id, seen_in_window),
            rows.owned_drift_window(VariableValueDrift.detected_at),
            *active_drift_clauses(VariableValueDrift, rows.now),
        )
        .order_by(VariableValueDrift.detected_at.desc())
        .options(lazyload(VariableValueDrift.scans))
    ).all()
    sightings_by_drift = load_value_sightings(
        session, [drift.id for drift, _ in found], seen_in_window
    )
    return [
        DriftAlertCandidate(
            id=drift.id,
            scan_config_id=None,
            scope_type=SCOPE_VARIABLE_VALUE_DRIFT,
            scope_ref=str(drift.id),
            event_id=drift.event_id,
            event_type_id=None,
            bucket=drift.detected_at,
            direction="spike",
            actual_count=float(len(drift.observed_values)),
            expected_count=0.0,
            drift_field=variable_name,
            drift_type="value_drift",
            sample_value=trim_alert_text(", ".join(drift.observed_values)),
            owner_scan_config_ids=frozenset(
                sighting.scan_config_id for sighting in sightings_by_drift.get(drift.id, ())
            ),
            sightings=tuple(
                DriftSighting(
                    scan_config_id=sighting.scan_config_id,
                    bucket=sighting.last_seen_at,
                    actual_count=float(len(sighting.observed_values)),
                    sample_value=trim_alert_text(", ".join(sighting.observed_values)),
                )
                for sighting in sightings_by_drift.get(drift.id, ())
            ),
        )
        for drift, variable_name in found
    ]


def load_property_drift_candidates(
    session: Session, rows: CandidateRows
) -> list[DriftAlertCandidate]:
    """Load one project-global candidate per active owned ``PropertyDrift``.

    Every scan in the project sees the same owned drifts so shared project-global
    rule state alerts once per drift and never closes early when another scan runs.
    ``owner_scan_config_ids`` lets scan-bound rules match only their own scans.
    """
    found = session.execute(
        select(PropertyDrift, Variable.name)
        .join(Variable, Variable.id == PropertyDrift.variable_id)
        .where(
            PropertyDrift.project_id == rows.project_id,
            has_owner_clause(PROPERTY_DRIFT_SCANS, PropertyDrift.id),
            rows.owned_drift_window(PropertyDrift.detected_at),
            *active_property_drift_filters(rows.now),
        )
        .order_by(PropertyDrift.detected_at.desc())
        .options(lazyload(PropertyDrift.scans))
    ).all()
    owners_by_drift = load_drift_owners(
        session, PROPERTY_DRIFT_SCANS, [drift.id for drift, _ in found]
    )
    return [
        property_drift_candidate(
            drift,
            variable_name=variable_name,
            scan_config_id=None,
            owner_scan_config_ids=frozenset(owners_by_drift.get(drift.id, ())),
        )
        for drift, variable_name in found
    ]


def load_drift_candidates(session: Session, rows: CandidateRows) -> list[DriftAlertCandidate]:
    """Every family whose rows belong to a scan. A new one added here reaches both callers."""
    return [
        *load_schema_drift_candidates(session, rows),
        *load_distribution_drift_candidates(session, rows),
        *load_release_regression_candidates(session, rows),
        *load_variable_value_drift_candidates(session, rows),
        *load_property_drift_candidates(session, rows),
    ]


def load_replay_candidates(session: Session, rows: ReplayRows) -> list[DriftAlertCandidate]:
    """Every replayed family except the volume and catalog-metric anomalies.

    Lifecycle findings are dispatched by a scan's run, so a project with no scan
    has none to replay.
    """
    candidates = load_drift_candidates(session, rows)
    has_scan = session.scalar(
        select(ScanConfig.id).where(ScanConfig.project_id == rows.project_id).limit(1)
    )
    if has_scan is not None:
        candidates += load_lifecycle_candidates(session, rows.project_id, *rows.lifecycle())
    return candidates


# ``scope_ref`` is String(64): ``successor_silent:`` (17) + a uuid hex (32) = 49.
_LIFECYCLE_KINDS = (LIFECYCLE_KIND_SUNSET_OVERDUE, LIFECYCLE_KIND_SUCCESSOR_SILENT)


def lifecycle_scope_ref(kind: str, event_id: uuid.UUID) -> str:
    """The stable alert scope key for one (kind, event) finding."""
    return f"{kind}:{event_id.hex}"


def format_per_day(value: float | int | None) -> str:
    """Format a per-day count as a rounded integer with thousands separators (e.g. ``"1,240"``)."""
    return f"{round(float(value or 0)):,}"


def _lifecycle_detail(
    *,
    kind: str,
    event_name: str,
    volume_24h: float | int | None,
    sunset_at: datetime | None,
) -> str:
    """The clause after the headline.

    e.g. ``signup still receives 1,240/day, sunset 2026-09-01``.
    """
    if kind == LIFECYCLE_KIND_SUNSET_OVERDUE:
        detail = f"{event_name} still receives {format_per_day(volume_24h)}/day"
        sunset = optional_to_utc(sunset_at)
        if sunset is not None:
            detail += f", sunset {sunset.date().isoformat()}"
        return detail
    return f"{event_name} received no events in 7 days"


def load_lifecycle_candidates(
    session: Session, project_id: uuid.UUID, *extra: ColumnElement[bool]
) -> list[DriftAlertCandidate]:
    """Load open project lifecycle findings, narrowed by ``extra``.

    Project-global like a catalog metric: findings belong to an event rather
    than a scan (see ``worker.tasks.metrics.lifecycle_alerts``).
    """
    related = aliased(Event)
    successor = aliased(Event)
    rows = session.execute(
        select(
            LifecycleFinding.id,
            LifecycleFinding.event_id,
            LifecycleFinding.kind,
            LifecycleFinding.first_seen_at,
            LifecycleFinding.volume_24h,
            LifecycleFinding.related_event_id,
            related.name,
            Event.name,
            Event.sunset_at,
            Event.superseded_by_event_id,
            successor.name,
        )
        .join(Event, Event.id == LifecycleFinding.event_id)
        .outerjoin(related, related.id == LifecycleFinding.related_event_id)
        .outerjoin(successor, successor.id == Event.superseded_by_event_id)
        .where(
            LifecycleFinding.project_id == project_id,
            LifecycleFinding.resolved_at.is_(None),
            LifecycleFinding.kind.in_(_LIFECYCLE_KINDS),
            *extra,
        )
        .order_by(LifecycleFinding.first_seen_at, LifecycleFinding.event_id)
    ).all()

    candidates: list[DriftAlertCandidate] = []
    for (
        finding_id,
        event_id,
        kind,
        first_seen_at,
        volume_24h,
        related_event_id,
        related_name,
        event_name,
        sunset_at,
        superseded_by_event_id,
        successor_name,
    ) in rows:
        kind_value = str(kind)
        is_sunset = kind_value == LIFECYCLE_KIND_SUNSET_OVERDUE
        # Both kinds hang on the DEPRECATED event, and so does the candidate's
        # ``event_id``. A silent-successor message NAMES the silent one: the
        # finding's ``related_event_id``, falling back to the event's current
        # ``superseded_by_event_id``.
        name = event_name
        if not is_sunset:
            if related_event_id is not None and related_name:
                name = related_name
            elif superseded_by_event_id is not None and successor_name:
                name = successor_name
        candidates.append(
            DriftAlertCandidate(
                # Lands on ``source_anomaly_id`` (no FK): the finding row.
                id=finding_id,
                scan_config_id=None,
                scope_type=SCOPE_LIFECYCLE,
                # Keyed on the finding's identity, (kind, deprecated event), so a
                # finding that resolves and comes back reuses its rule state.
                scope_ref=lifecycle_scope_ref(kind_value, event_id),
                event_id=event_id,
                event_type_id=None,
                bucket=optional_to_utc(first_seen_at) or datetime.now(UTC),
                # Sunset overdue: volume where there should be none. Silent
                # successor: none where there should be some. The matcher does not
                # gate lifecycle on direction; this only colours the message.
                direction="spike" if is_sunset else "drop",
                actual_count=float(volume_24h or 0) if is_sunset else 0.0,
                expected_count=0.0,
                drift_field=trim_alert_text(name, max_length=255),
                drift_type=kind_value,
                sample_value=trim_alert_text(
                    _lifecycle_detail(
                        kind=kind_value,
                        event_name=name,
                        volume_24h=volume_24h,
                        sunset_at=sunset_at,
                    )
                ),
            )
        )
    return candidates


def _metric_ids(scope_refs: Iterable[str]) -> set[uuid.UUID]:
    """The definition ids among metric-scope refs, without the malformed ones."""
    ids: set[uuid.UUID] = set()
    for scope_ref in scope_refs:
        try:
            ids.add(uuid.UUID(scope_ref))
        except ValueError:
            continue
    return ids


def _metric_column(
    session: Session, scope_refs: Iterable[str], column: InstrumentedAttribute[Any]
) -> dict[str, Any]:
    """``column`` of each catalog metric named by ``scope_refs``, keyed by scope ref."""
    metric_ids = _metric_ids(scope_refs)
    if not metric_ids:
        return {}
    return {
        str(metric_id): value
        for metric_id, value in session.execute(
            select(MetricDefinition.id, column).where(MetricDefinition.id.in_(metric_ids))
        ).all()
    }


def load_metric_units(session: Session, scope_refs: Iterable[str]) -> dict[str, str | None]:
    """Display unit by metric scope ref; a deleted or malformed ref has no entry."""
    return _metric_column(session, scope_refs, MetricDefinition.unit)


def _scope_label(
    candidate: AlertMatchCandidate,
    event_names: Mapping[uuid.UUID, str],
    event_type_names: Mapping[uuid.UUID, str],
) -> str | None:
    """The label of a scope that is not itself an event, event type or metric."""
    scope_type = candidate.scope_type
    event_id, event_type_id = candidate.event_id, candidate.event_type_id
    event_name = event_names.get(event_id) if event_id is not None else None
    event_type_name = event_type_names.get(event_type_id) if event_type_id is not None else None
    drift_field = getattr(candidate, "drift_field", None)
    field = drift_field or candidate.scope_ref

    if scope_type == MetricScopeType.project_total.value:
        # The ref is the scan config's id: there is no entity to look up.
        return "All events"
    if scope_type == SCOPE_SCHEMA_DRIFT and event_type_id is not None:
        return f"{event_type_name or 'Event type'}.{field}"
    if scope_type == SCOPE_DISTRIBUTION_DRIFT:
        owner = "All events" if event_type_id is None else event_type_name or "Event type"
        return f"{owner}.{field}"
    if scope_type == SCOPE_VARIABLE_VALUE_DRIFT and event_id is not None:
        return f"{event_name or 'Event'}.{field}"
    if scope_type == SCOPE_PROPERTY_DRIFT:
        return property_drift_scope_name(event_name, field)
    if scope_type == SCOPE_RELEASE_REGRESSION:
        return event_name if event_id is not None else event_type_name
    if scope_type == SCOPE_LIFECYCLE:
        # The DEPRECATED event; a silent successor is named by the drift line.
        return event_name
    if scope_type == SCOPE_SOURCE_FRESHNESS:
        return drift_field
    return None


def build_alert_scope_names(
    session: Session, candidates: Sequence[AlertMatchCandidate]
) -> dict[tuple[str, str], str]:
    """Return display labels keyed by ``(scope_type, scope_ref)`` for every candidate.

    Falls back to ``scope_ref`` when unresolved and trims via ``trim_scope_name``
    so delivery items, digest buffers, and payload snapshots fit bounded columns.
    """
    event_ids = {c.event_id for c in candidates if c.event_id is not None}
    event_type_ids = {c.event_type_id for c in candidates if c.event_type_id is not None}
    event_names: dict[uuid.UUID, str] = {}
    event_type_names: dict[uuid.UUID, str] = {}
    if event_ids:
        for event_id, name in session.execute(
            select(Event.id, Event.name).where(Event.id.in_(event_ids))
        ).all():
            event_names[event_id] = name
    if event_type_ids:
        for event_type_id, display_name, name in session.execute(
            select(EventType.id, EventType.display_name, EventType.name).where(
                EventType.id.in_(event_type_ids)
            )
        ).all():
            event_type_names[event_type_id] = display_name or name
    metric_names = _metric_column(
        session,
        (c.scope_ref for c in candidates if c.scope_type == SCOPE_METRIC),
        MetricDefinition.display_name,
    )

    names: dict[tuple[str, str], str] = {
        **{(MetricScopeType.event.value, str(key)): name for key, name in event_names.items()},
        **{
            (MetricScopeType.event_type.value, str(key)): name
            for key, name in event_type_names.items()
        },
        **{(SCOPE_METRIC, scope_ref): name for scope_ref, name in metric_names.items()},
    }
    for candidate in candidates:
        key = (candidate.scope_type, candidate.scope_ref)
        label = _scope_label(candidate, event_names, event_type_names)
        if label is not None:
            names[key] = label
        else:
            names.setdefault(key, candidate.scope_ref)
    return {key: trim_scope_name(name) for key, name in names.items()}


def build_event_type_by_event_id(
    session: Session, candidates: Iterable[AlertMatchCandidate]
) -> dict[uuid.UUID, uuid.UUID]:
    """Map ``event_id`` to ``event_type_id`` for candidates carrying an event without a type.

    Event-anchored signals store NULL ``event_type_id`` so they never leak into
    event-type queries; ``alerting_matching.filter_matches_anomaly`` uses this
    map to evaluate ``event_type`` filters.
    """
    event_ids = {
        c.event_id for c in candidates if c.event_id is not None and c.event_type_id is None
    }
    if not event_ids:
        return {}
    return {
        event_id: event_type_id
        for event_id, event_type_id in session.execute(
            select(Event.id, Event.event_type_id).where(Event.id.in_(event_ids))
        ).all()
    }
