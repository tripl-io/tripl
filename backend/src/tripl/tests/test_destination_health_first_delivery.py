"""The destination rollup holds when a rule's first delivery lands between its queries."""

from __future__ import annotations

from typing import Any

from httpx import AsyncClient
from sqlalchemy import event, select
from sqlalchemy.orm import ORMExecuteState, Session

from tripl.models.alert_destination import AlertDestination
from tripl.services.alerting.alerting_health import load_destination_health
from tripl.tests._signal_verdicts import _route_total_to_incident, _seed
from tripl.tests.conftest import TestSessionLocal


async def test_a_rule_unseen_by_the_first_query_does_not_break_the_page(
    client: AsyncClient,
) -> None:
    seeded = await _seed(client, "health-first-delivery")
    await _route_total_to_incident(client, seeded)
    calls = 0

    def _first_query_ran_earlier(state: ORMExecuteState) -> Any:
        nonlocal calls
        calls += 1
        if calls > 1:
            return None
        # The delivery was not committed yet when the first statement read.
        return state.invoke_statement(statement=state.statement.where(False))  # type: ignore[attr-defined]

    async with TestSessionLocal() as session:
        destination_id = (await session.scalars(select(AlertDestination.id))).one()
        event.listen(Session, "do_orm_execute", _first_query_ran_earlier)
        try:
            health = await load_destination_health(session, [destination_id])
        finally:
            event.remove(Session, "do_orm_execute", _first_query_ran_earlier)

    assert calls > 1
    [rule] = health[destination_id].rules.values()
    assert rule.incident_count == 1
