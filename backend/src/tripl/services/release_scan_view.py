"""One scan that records an app version, read cheaply for a release scorecard.

A scorecard needs the whole project-total version series only from the moment
the target release first appeared (before that its share is zero), so the series
is loaded from there. Finding the target's raw spellings and that first bucket
takes two small grouped queries; a version that was never seen costs no series.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.scan_config import ScanConfig
from tripl.services.metric_series_service import load_project_version_rows
from tripl.services.release_scorecard_model import (
    ReleaseState,
    SeriesRows,
    counts_as_target,
    release_state,
)
from tripl.services.version_activation import compile_prerelease_pattern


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
        self._states: dict[str, tuple[ReleaseState, SeriesRows]] = {}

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
        cached = self._states.get(target)
        if cached is not None:
            return cached[0]
        matched = await self.matched_versions(target)
        series: SeriesRows = {}
        if matched:
            first = await self._session.scalar(
                select(func.min(EventMetricBreakdown.bucket)).where(
                    *_type_level_rows(self.config),
                    EventMetricBreakdown.is_other.is_(False),
                    EventMetricBreakdown.breakdown_value.in_(matched),
                    EventMetricBreakdown.count > 0,
                )
            )
            series = await load_project_version_rows(
                self._session,
                project_id=self._project_id,
                scan_config_id=self.config.id,
                time_from=first,
                time_to=None,
            )
        state = release_state(
            series,
            target,
            share_min=self.config.app_version_active_share_min,
            prerelease_pattern=self.prerelease_pattern,
        )
        if state.latest_bucket is None:
            state = ReleaseState(
                state.status,
                state.matched_versions,
                state.first_seen_at,
                state.live_since,
                await self.latest_bucket(),
                state.bucket_interval,
            )
        self._states[target] = (state, series)
        return state
