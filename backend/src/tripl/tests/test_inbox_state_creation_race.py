"""Triage of an untouched incident survives another writer creating its row first.

SQLite admits one writer, so the competitor's row is written through the same
connection between the lookup and the insert.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import event, insert, select
from sqlalchemy.orm import ORMExecuteState, Session

from tripl.models.alert_correlation_state import AlertCorrelationState
from tripl.services import _alerting_deliveries as deliveries
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_signal_verdicts import _route_total_to_incident, _seed

_Get = Callable[[Any, uuid.UUID, uuid.UUID], Awaitable[AlertCorrelationState]]


async def _single(session: Any, project_id: uuid.UUID, group_id: uuid.UUID) -> Any:
    return await deliveries._get_or_create_correlation_state(
        session, project_id=project_id, correlation_group_id=group_id
    )


async def _bulk(session: Any, project_id: uuid.UUID, group_id: uuid.UUID) -> Any:
    states = await deliveries._load_or_create_correlation_states(
        session, project_id=project_id, correlation_group_ids=[group_id]
    )
    return states[group_id]


@pytest.mark.parametrize("peer_wins", [False, True])
@pytest.mark.parametrize("get", [_single, _bulk])
async def test_the_state_row_is_created_once(
    client: AsyncClient, get: _Get, peer_wins: bool
) -> None:
    seeded = await _seed(client, f"state-race-{get.__name__.strip('_')}-{int(peer_wins)}")
    project_id = uuid.UUID(seeded.ids["project_id"])
    group_id = await _route_total_to_incident(client, seeded)
    peer_id = uuid.uuid4()
    raced = False

    def _peer_writes(state: ORMExecuteState) -> Any:
        nonlocal raced
        if (
            raced
            or not state.is_select
            or "FROM alert_correlation_states" not in str(state.statement)
        ):
            return None
        raced = True
        result = state.invoke_statement().freeze()
        state.session.connection().execute(
            insert(AlertCorrelationState).values(
                id=peer_id,
                project_id=project_id,
                correlation_group_id=group_id,
                status="acknowledged",
            )
        )
        return result()

    if peer_wins:
        event.listen(Session, "do_orm_execute", _peer_writes)
    try:
        async with TestSessionLocal() as session:
            state = await get(session, project_id, group_id)
            got = (state.id, str(state.status))
            await session.commit()
    finally:
        if peer_wins:
            event.remove(Session, "do_orm_execute", _peer_writes)

    async with TestSessionLocal() as session:
        [row] = (await session.scalars(select(AlertCorrelationState))).all()
    assert raced is peer_wins
    assert row.id == got[0]
    assert got[1] == ("acknowledged" if peer_wins else "open")
    if peer_wins:
        assert row.id == peer_id
