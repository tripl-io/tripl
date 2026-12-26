"""A generation that waited on the model keeps a summary stored in the meantime."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.incident_summary import IncidentSummary
from tripl.schemas.incident_summary import IncidentSummaryResponse
from tripl.services.ai import llm_service
from tripl.services.signals import incident_summary_service
from tripl.tests._incident_summary_seed import (
    BUCKET,
    GOOD_REPLY,
    SeededIncident,
    add_item,
    enable_ai,
    registered_user,
    seed_incident,
)
from tripl.tests.conftest import TestSessionLocal

pytestmark = pytest.mark.asyncio


async def _ensure(seeded: SeededIncident, *, force: bool) -> IncidentSummaryResponse:
    user = await registered_user()
    async with TestSessionLocal() as session:
        return await incident_summary_service.ensure_summary(
            session, seeded.slug, seeded.group_id, user, force=force
        )


@pytest.mark.parametrize(
    ("existing", "stale", "force"),
    [(False, False, False), (True, False, True), (True, True, False), (True, True, True)],
    ids=["no-row", "forced", "stale", "stale-forced"],
)
async def test_the_summary_stored_during_the_model_call_wins(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    existing: bool,
    stale: bool,
    force: bool,
) -> None:
    seeded = await seed_incident(client, f"sum-race-{int(existing)}{int(stale)}{int(force)}")
    enable_ai(monkeypatch)
    loop = asyncio.get_running_loop()
    reply = {"text": GOOD_REPLY}
    concurrent: list[IncidentSummaryResponse] = []
    slow_call_pending = False

    def complete(*_args: Any, **_kwargs: Any) -> str:
        nonlocal slow_call_pending
        if not slow_call_pending:
            return reply["text"]
        slow_call_pending = False
        mine = reply["text"]
        reply["text"] = GOOD_REPLY.replace("dropped 75%", "fell sharply")
        future = asyncio.run_coroutine_threadsafe(_ensure(seeded, force=True), loop)
        concurrent.append(future.result(timeout=30))
        return mine

    monkeypatch.setattr(llm_service, "complete", complete)
    if existing:
        await _ensure(seeded, force=False)
    if stale:
        await add_item(seeded, bucket=BUCKET + timedelta(hours=1), actual=10)
    slow_call_pending = True

    slow = await _ensure(seeded, force=force)

    [newer] = concurrent
    assert newer.summary is not None
    assert slow.summary == newer.summary
    async with TestSessionLocal() as session:
        [row] = (await session.scalars(select(IncidentSummary))).all()
    assert "fell sharply" in str(row.sentences)
