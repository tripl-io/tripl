"""Scorecard contract notes count a drift exactly while the drift lists do."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.domain_enums import SchemaDriftType
from tripl.models.event import Event
from tripl.models.property_drift import PropertyDrift, PropertyDriftScan
from tripl.models.schema_drift import SchemaDrift
from tripl.models.variable import Variable
from tripl.models.variable_value_drift import VariableValueDrift, VariableValueDriftScan
from tripl.tests._plan_branches import _seed_plan
from tripl.tests._release_scorecard import (
    GO_LIVE_HOUR,
    HOURS,
    _main_variable,
    scorecard,
    seed_branch,
    seed_event_counts,
    seed_events,
    seed_scan,
)
from tripl.tests.conftest import TestSessionLocal

_DAY = timedelta(days=1)
# name: (status, snooze ends in, detected ago, property excluded, shown)
_STATES: dict[str, tuple[str, timedelta | None, timedelta, bool, bool]] = {
    "open": ("open", None, _DAY, False, True),
    "snooze-over": ("snoozed", -_DAY, _DAY, False, True),
    "snoozed": ("snoozed", _DAY, _DAY, False, False),
    "accepted": ("accepted", None, _DAY, False, False),
    "false-positive": ("false_positive", None, _DAY, False, False),
    "aged-out": ("open", None, 31 * _DAY, False, False),
    "excluded": ("open", None, _DAY, True, False),
}
# A schema drift names a field, not a property, so exclusion does not apply.
_CASES = [
    (kind, state)
    for kind in ("property_drift", "value_drift", "schema_drift")
    for state in _STATES
    if not (kind == "schema_drift" and state == "excluded")
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "state"), _CASES)
async def test_contract_note_follows_drift_activity(
    client: AsyncClient, kind: str, state: str
) -> None:
    status, snooze_in, age, excluded, shown = _STATES[state]
    slug = f"rsc-act-{kind}-{state}".replace("_", "-")
    await _seed_plan(client, slug)
    ids = await seed_events(client, slug, ["pay"])
    scan = await seed_scan(
        slug, "ios", versions={"6.20.0": (0, HOURS, 1000), "6.21.0": (GO_LIVE_HOUR, HOURS, 500)}
    )
    await seed_event_counts(scan, ids["pay"], {"6.21.0": 5})
    await seed_branch(client, slug, "ship", target="6.21.0", scope=[ids["pay"]])
    project_id, variable_id = await _main_variable(slug)

    now = datetime.now(UTC)
    lifecycle: dict[str, Any] = {
        "status": status,
        "snoozed_until": None if snooze_in is None else now + snooze_in,
        "detected_at": now - age,
    }
    async with TestSessionLocal() as session:
        variable = await session.get(Variable, variable_id)
        assert variable is not None
        variable.excluded_from_scans = excluded
        context: dict[str, Any] = {
            "project_id": project_id,
            "variable_id": variable_id,
            "event_id": ids["pay"],
        }
        if kind == "property_drift":
            session.add(
                PropertyDrift(
                    kind="missing_required",
                    scans=[PropertyDriftScan(scan_config_id=scan)],
                    **context,
                    **lifecycle,
                )
            )
        elif kind == "value_drift":
            session.add(
                VariableValueDrift(
                    observed_values=["x"],
                    scans=[VariableValueDriftScan(scan_config_id=scan)],
                    **context,
                    **lifecycle,
                )
            )
        else:
            type_id = await session.scalar(
                select(Event.event_type_id).where(Event.id == ids["pay"])
            )
            session.add(
                SchemaDrift(
                    event_type_id=type_id,
                    field_name="after",
                    drift_type=SchemaDriftType.type_changed.value,
                    scan_config_id=scan,
                    **lifecycle,
                )
            )
        await session.commit()

    card = await scorecard(slug, "6.21.0")

    [event] = card.events
    assert [s.kind for s in event.contract] == ([kind] if shown else [])
    assert card.totals.breaks_contract == int(shown)
