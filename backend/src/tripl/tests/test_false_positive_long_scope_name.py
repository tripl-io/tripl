"""A false-positive verdict fits the scope's label into its column."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import String, select

from tripl.models.anomaly_scope_override import AnomalyScopeOverride
from tripl.services.alerting.alerting_deliveries import (
    FalsePositiveScope,
    tune_false_positive_scopes,
)
from tripl.tests._docs_helpers import create_project
from tripl.tests.conftest import TestSessionLocal


@pytest.mark.parametrize("first", ["short", "x" * 500], ids=["short", "long"])
@pytest.mark.parametrize("second", ["y" * 500, None], ids=["long", "unnamed"])
async def test_the_stored_name_is_trimmed_on_create_and_on_update(
    client: AsyncClient, first: str, second: str | None
) -> None:
    project = await create_project(client, f"long-scope-{len(first)}-{len(second or '')}")
    scope_type = AnomalyScopeOverride.__table__.c.scope_name.type
    assert isinstance(scope_type, String) and scope_type.length
    ref = str(uuid.uuid4())
    stored: list[str] = []
    for name in (first, second):
        async with TestSessionLocal() as session:
            await tune_false_positive_scopes(
                session,
                project_id=uuid.UUID(project["id"]),
                scopes=[FalsePositiveScope(None, "event", ref, name)],
            )
            await session.commit()
            override = (await session.scalars(select(AnomalyScopeOverride))).one()
            stored.append(override.scope_name or "")

    assert all(len(name) <= scope_type.length for name in stored)
    assert stored[0].startswith(first[:5])
    assert stored[1] == stored[0] if second is None else stored[1].startswith("yyy")
