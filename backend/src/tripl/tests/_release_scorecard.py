"""A release with event counts before and after go-live."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.data_source import DataSource
from tripl.models.event import Event
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.plan_branch import BranchKind, PlanBranch
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.variable import Variable
from tripl.services.metrics import release_scorecard_service
from tripl.tests._plan_branches import _create_branch
from tripl.tests._project_ids import project_id_by_slug
from tripl.tests.conftest import TestSessionLocal

# Recent: drift findings age out against the wall clock.
T0 = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(days=5)
HOURS = 72
GO_LIVE_HOUR = 30
VERSION_COLUMN = "app_version"


def _hours(start: int, stop: int) -> list[datetime]:
    return [T0 + timedelta(hours=h) for h in range(start, stop)]


async def seed_scan(
    slug: str,
    name: str,
    *,
    versions: dict[str, tuple[int, int, int]],
    event_type_id: uuid.UUID | None = None,
    platform_column: str | None = None,
    column: str | None = VERSION_COLUMN,
    carried_type_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """A scan with per-type version rows: ``version -> (first hour, stop hour, count per hour)``."""
    project_id = await project_id_by_slug(slug)
    async with TestSessionLocal() as session:
        source = DataSource(
            id=uuid.uuid4(),
            name=f"ds-{uuid.uuid4().hex[:8]}",
            db_type="clickhouse",
            host="localhost",
            port=8123,
            database_name="default",
            username="default",
            password_encrypted="",
        )
        session.add(source)
        await session.flush()
        scan = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=source.id,
            project_id=project_id,
            event_type_id=event_type_id,
            name=name,
            base_query="SELECT 1",
            time_column="time",
            cardinality_threshold=100,
            interval="1h",
            app_version_column=column,
            platform_column=platform_column,
        )
        session.add(scan)
        await session.flush()
        type_id = carried_type_id or await session.scalar(select(Event.event_type_id).limit(1))
        for version, (start, stop, count) in versions.items():
            for bucket in _hours(start, stop):
                session.add(
                    EventMetricBreakdown(
                        scan_config_id=scan.id,
                        event_id=None,
                        event_type_id=type_id,
                        bucket=bucket,
                        breakdown_column=column or VERSION_COLUMN,
                        breakdown_value=version,
                        is_other=False,
                        count=count,
                    )
                )
        await session.commit()
        return scan.id


async def seed_event_counts(
    scan_id: uuid.UUID, event_id: uuid.UUID, counts: dict[str, int], *, column: str = VERSION_COLUMN
) -> None:
    async with TestSessionLocal() as session:
        for version, count in counts.items():
            session.add(
                EventMetricBreakdown(
                    scan_config_id=scan_id,
                    event_id=event_id,
                    event_type_id=None,
                    bucket=T0 + timedelta(hours=40),
                    breakdown_column=column,
                    breakdown_value=version,
                    is_other=False,
                    count=count,
                )
            )
        await session.commit()


async def seed_events(client: AsyncClient, slug: str, names: list[str]) -> dict[str, uuid.UUID]:
    """Events on main (``_seed_plan`` makes the event type ``track``)."""
    types = await client.get(f"/api/v1/projects/{slug}/event-types")
    type_id = next(t["id"] for t in types.json() if t["name"] == "track")
    for name in names:
        resp = await client.post(
            f"/api/v1/projects/{slug}/events", json={"event_type_id": type_id, "name": name}
        )
        assert resp.status_code == 201, resp.text
    listing = await client.get(f"/api/v1/projects/{slug}/events")
    return {e["name"]: uuid.UUID(e["id"]) for e in listing.json()["items"]}


async def seed_branch(
    client: AsyncClient,
    slug: str,
    name: str,
    *,
    target: str | None,
    scope: list[uuid.UUID] | None,
    status: str = "merged",
) -> uuid.UUID:
    """A working branch put straight into the state a merge would leave it in."""
    branch_id = uuid.UUID(await _create_branch(client, slug, name))
    async with TestSessionLocal() as session:
        branch = await session.get(PlanBranch, branch_id)
        assert branch is not None
        branch.target_version = target
        branch.scope_event_ids = None if scope is None else [str(i) for i in scope]
        branch.status = status
        if status == "merged":
            branch.merged_at = datetime.now(UTC)
        await session.commit()
    return branch_id


async def scorecard(slug: str, version: str, **kwargs: Any) -> Any:
    project_id = await project_id_by_slug(slug)
    async with TestSessionLocal() as session:
        return await release_scorecard_service.build_scorecard(
            session, project_id, version=version, **kwargs
        )


async def _main_variable(slug: str) -> tuple[uuid.UUID, uuid.UUID]:
    """A variable on main: (project id, variable id)."""
    async with TestSessionLocal() as session:
        project_id = await session.scalar(select(Project.id).where(Project.slug == slug))
        branch_id = await session.scalar(
            select(PlanBranch.id).where(
                PlanBranch.project_id == project_id, PlanBranch.kind == BranchKind.main.value
            )
        )
        assert project_id is not None and branch_id is not None
        variable = Variable(
            id=uuid.uuid4(), project_id=project_id, branch_id=branch_id, name="plan"
        )
        session.add(variable)
        await session.commit()
        return project_id, variable.id
