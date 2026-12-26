"""Every triage action writes the same columns on all three drift kinds."""

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

import pytest
from fastapi import HTTPException
from httpx import AsyncClient

from tripl.models.property_drift import PropertyDrift
from tripl.models.schema_drift import SchemaDrift
from tripl.models.user import User
from tripl.models.variable_value_drift import VariableValueDrift
from tripl.schemas.drift_action import DriftActionRequest
from tripl.schemas.property_drift import PropertyDriftActionRequest
from tripl.schemas.schema_drift import SchemaDriftActionRequest
from tripl.schemas.variable_value_drift import VariableValueDriftActionRequest
from tripl.services.events import (
    property_drift_service,
    schema_drift_service,
    variable_value_drift_service,
)
from tripl.services.events.drift_triage import apply_triage
from tripl.tests._value_drift import _seed
from tripl.tests.conftest import TestSessionLocal

EARLIER = datetime.now(UTC) - timedelta(days=2)
LATER = datetime.now(UTC) + timedelta(days=2)

type Drift = SchemaDrift | VariableValueDrift | PropertyDrift


class _Service(NamedTuple):
    model: type[SchemaDrift] | type[VariableValueDrift] | type[PropertyDrift]
    request: type[DriftActionRequest]
    apply: Callable[..., Awaitable[Any]]


SERVICES = [
    pytest.param(
        _Service(SchemaDrift, SchemaDriftActionRequest, schema_drift_service.apply_drift_action),
        id="schema",
    ),
    pytest.param(
        _Service(
            VariableValueDrift,
            VariableValueDriftActionRequest,
            variable_value_drift_service.apply_drift_action,
        ),
        id="value",
    ),
    pytest.param(
        _Service(
            PropertyDrift,
            PropertyDriftActionRequest,
            property_drift_service.apply_property_drift_action,
        ),
        id="property",
    ),
]


def _triaged(model: Callable[..., Drift], previous_user: uuid.UUID) -> Drift:
    """A row an earlier action filled in, so a column left untouched shows."""
    return model(
        status="snoozed",
        resolved_at=EARLIER,
        resolved_by=previous_user,
        snoozed_until=EARLIER,
        resolution_note="earlier",
    )


@pytest.mark.parametrize("model", [SchemaDrift, VariableValueDrift, PropertyDrift])
@pytest.mark.parametrize(
    ("action", "status", "is_resolved", "names_user"),
    [
        ("accept", "accepted", True, True),
        ("snooze", "snoozed", False, True),
        ("false_positive", "false_positive", True, True),
        ("reopen", "open", False, False),
    ],
)
def test_each_action_writes_every_triage_column(
    model: Callable[..., Drift],
    action: str,
    status: str,
    is_resolved: bool,
    names_user: bool,
) -> None:
    drift = _triaged(model, uuid.uuid4())
    user = User(id=uuid.uuid4())
    until = LATER if action == "snooze" else None
    before = datetime.now(UTC)

    apply_triage(drift, DriftActionRequest(action=action, snoozed_until=until), user)

    assert drift.status == status
    assert drift.snoozed_until == until
    assert drift.resolved_by == (user.id if names_user else None)
    if is_resolved:
        assert drift.resolved_at is not None and drift.resolved_at >= before
    else:
        assert drift.resolved_at is None


@pytest.mark.parametrize("action", ["accept", "snooze", "false_positive", "reopen"])
@pytest.mark.parametrize(
    ("sent", "kept"),
    [({}, "earlier"), ({"note": None}, None), ({"note": "new"}, "new")],
    ids=["omitted", "null", "text"],
)
def test_note_rule(action: str, sent: dict[str, str | None], kept: str | None) -> None:
    drift = _triaged(SchemaDrift, uuid.uuid4())
    until = LATER if action == "snooze" else None

    data = DriftActionRequest.model_validate({"action": action, "snoozed_until": until, **sent})
    apply_triage(drift, data, User(id=uuid.uuid4()))

    assert drift.resolution_note == (None if action == "reopen" else kept)


@pytest.mark.asyncio
@pytest.mark.parametrize("service", SERVICES)
async def test_an_unknown_action_is_refused(client: AsyncClient, service: _Service) -> None:
    slug = "drift-triage-unknown"
    variable_id, event_id = await _seed(client, slug)
    event = (await client.get(f"/api/v1/projects/{slug}/events/{event_id}")).json()
    own: dict[str, Any]
    if service.model is SchemaDrift:
        own = {
            "event_type_id": uuid.UUID(event["event_type_id"]),
            "field_name": "f",
            "drift_type": "new_field",
        }
    else:
        own = {
            "project_id": uuid.UUID(event["project_id"]),
            "variable_id": uuid.UUID(variable_id),
            "event_id": uuid.UUID(event_id),
        }
    if service.model is PropertyDrift:
        own["kind"] = "new_property"
    async with TestSessionLocal() as session:
        drift = service.model(**own, status="false_positive", resolution_note="kept")
        session.add(drift)
        await session.commit()
        drift_id = drift.id

    # Past the request schema on purpose: the service answers for itself.
    data = service.request.model_construct(action="archive", note=None, snoozed_until=None)
    async with TestSessionLocal() as session:
        with pytest.raises(HTTPException) as refused:
            await service.apply(session, slug, drift_id, data, User(id=uuid.uuid4()))
    assert refused.value.status_code == 422

    async with TestSessionLocal() as session:
        stored = await session.get(service.model, drift_id)
        assert stored is not None
        assert (stored.status, stored.resolution_note) == ("false_positive", "kept")
