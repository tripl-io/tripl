"""One scan that records an app version, read cheaply for a release scorecard.

A scorecard needs the whole project-total version series only from the moment
the target release first appeared (before that its share is zero), so the series
is loaded from there. Finding the target's raw spellings and that first bucket
takes two small grouped queries; a version that was never seen costs no series.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core.analyzers.version_activation import compile_prerelease_pattern
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.scan_config import ScanConfig
from tripl.services.metrics.metric_series_service import load_project_version_rows
from tripl.services.metrics.release_scorecard_model import (
    ReleaseState,
    SeriesRows,
    counts_as_target,
    release_state,
)


def _type_level_rows(config: ScanConfig) -> tuple[ColumnElement[bool], ...]:
    return (
        EventMetricBreakdown.scan_config_id == config.id,
        EventMetricBreakdown.breakdown_column == config.app_version_column,
        EventMetricBreakdown.event_id.is_(None),
        EventMetricBreakdown.event_type_id.is_not(None),
    )


class ScanView:
    """A scan with an app version column; reads its stored data lazily."""

    def __init__(self, session: AsyncSession, project_id: uuid.UUID, config: ScanConfig) -> None:
        self._session = session
        self._project_id = project_id
        self.config = config
        self.prerelease_pattern = compile_prerelease_pattern(config.app_version_prerelease_pattern)
        self._versions: list[str] | None = None
        self._latest: datetime | None = None
        self._latest_loaded = False
        self._type_ids: set[uuid.UUID] | None = None
        self._states: dict[str, ReleaseState] = {}

    async def versions(self) -> list[str]:
        """Distinct non-"Other" version values with traffic (small: one row per value)."""
        if self._versions is None:
            rows = await self._session.scalars(
                select(EventMetricBreakdown.breakdown_value)
                .where(*_type_level_rows(self.config), EventMetricBreakdown.is_other.is_(False))
                .group_by(EventMetricBreakdown.breakdown_value)
                .having(func.sum(EventMetricBreakdown.count) > 0)
            )
            self._versions = [str(v) for v in rows.all()]
        return self._versions

    async def matched_versions(self, target: str) -> list[str]:
        return [
            v for v in await self.versions() if counts_as_target(v, target, self.prerelease_pattern)
        ]

    async def latest_bucket(self) -> datetime | None:
        if not self._latest_loaded:
            self._latest = await self._session.scalar(
                select(func.max(EventMetricBreakdown.bucket)).where(*_type_level_rows(self.config))
            )
            self._latest_loaded = True
        return self._latest

    async def type_ids(self) -> set[uuid.UUID]:
        """Event types the scan stores type-level rows for."""
        if self._type_ids is None:
            rows = await self._session.scalars(
                select(EventMetricBreakdown.event_type_id)
                .where(*_type_level_rows(self.config))
                .distinct()
            )
            self._type_ids = {t for t in rows.all() if t is not None}
        return self._type_ids

    async def seen(self, target: str) -> bool:
        """Whether any stored version value is the target (cheap: no series loaded)."""
        return bool(await self.matched_versions(target))

    async def state(self, target: str) -> ReleaseState:
        return (await self.states([target]))[target]

    async def states(self, targets: Sequence[str]) -> dict[str, ReleaseState]:
        """The state of each target, from one series load shared by all of them."""
        missing = [t for t in dict.fromkeys(targets) if t not in self._states]
        if missing:
            await self._load_states(missing)
        return {t: self._states[t] for t in targets}

    async def _first_buckets(self, targets: Sequence[str]) -> dict[str, datetime]:
        """The first bucket with traffic of each target that has any."""
        matched = {t: set(await self.matched_versions(t)) for t in targets}
        if not any(matched.values()):
            return {}
        rows = await self._session.execute(
            select(EventMetricBreakdown.breakdown_value, func.min(EventMetricBreakdown.bucket))
            .where(
                *_type_level_rows(self.config),
                EventMetricBreakdown.is_other.is_(False),
                EventMetricBreakdown.count > 0,
            )
            .group_by(EventMetricBreakdown.breakdown_value)
        )
        by_version = {str(value): bucket for value, bucket in rows.all()}
        return {t: min(by_version[v] for v in found) for t, found in matched.items() if found}

    async def _load_states(self, targets: Sequence[str]) -> None:
        firsts = await self._first_buckets(targets)
        series: SeriesRows = {}
        if firsts:
            series = await load_project_version_rows(
                self._session,
                project_id=self._project_id,
                scan_config_id=self.config.id,
                time_from=min(firsts.values()),
                time_to=None,
            )
        for target in targets:
            self._states[target] = await self._state_from(series, target, firsts.get(target))

    async def _state_from(
        self, series: SeriesRows, target: str, first: datetime | None
    ) -> ReleaseState:
        # Cut to the target's own first bucket: the bucket interval is the
        # smallest gap in the slice, so a longer series changes the result.
        own: SeriesRows = {}
        if first is not None:
            cut = {k: [p for p in points if p[0] >= first] for k, points in series.items()}
            own = {k: points for k, points in cut.items() if points}
        state = release_state(
            own,
            target,
            share_min=self.config.app_version_active_share_min,
            prerelease_pattern=self.prerelease_pattern,
        )
        if state.latest_bucket is None:
            state = replace(state, latest_bucket=await self.latest_bucket())
        return state
