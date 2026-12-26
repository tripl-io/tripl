"""Both "describe" buttons send the fields, hold no transaction and report a failed call."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import replace

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy import select

from tripl.context import OrgRef, bound_org
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.organization import DEFAULT_ORG_ID
from tripl.services.ai import ai_service, llm_service
from tripl.services.settings import app_settings_service
from tripl.services.settings.app_settings_ai import AiConfig, env_ai_config
from tripl.tests.conftest import TestSessionLocal

_SUGGEST: dict[str, tuple[Callable[..., object], type]] = {
    "event": (ai_service.suggest_event_description, Event),
    "event type": (ai_service.suggest_event_type_descriptions, EventType),
}


async def _seed(client: AsyncClient) -> None:
    async def post(path: str, body: object) -> dict[str, str]:
        resp = await client.post(f"/api/v1/projects{path}", json=body)
        assert resp.status_code == 201, resp.text
        return resp.json()

    await post("", {"name": "Describe", "slug": "describe"})
    type_id = (await post("/describe/event-types", {"name": "track", "display_name": "Track"}))[
        "id"
    ]
    for field in (
        {"name": "screen", "display_name": "Screen", "field_type": "string", "order": 1},
        {
            "name": "plan",
            "display_name": "Plan",
            "field_type": "enum",
            "order": 2,
            "enum_options": ["free", "pro"],
            "description": "Paid plan",
        },
    ):
        await post(f"/describe/event-types/{type_id}/fields", field)
    await post("/describe/events", {"event_type_id": type_id, "name": "opened", "field_values": []})


@pytest.mark.asyncio
@pytest.mark.parametrize("answers", [True, False])
@pytest.mark.parametrize("what", _SUGGEST)
async def test_describe_ends_its_transaction_before_the_model_call(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, what: str, answers: bool
) -> None:
    await _seed(client)
    suggest, model = _SUGGEST[what]
    config = replace(env_ai_config(), ai_enabled=True, ai_api_key="key")

    async def get_config(_session: object, *, org_id: uuid.UUID) -> AiConfig:
        return config

    monkeypatch.setattr(app_settings_service, "get_ai_config", get_config)
    prompts: list[str] = []
    open_during_call: list[bool] = []

    async with TestSessionLocal() as session:

        def complete(_system: str, prompt: str, **_kwargs: object) -> str | None:
            prompts.append(prompt)
            open_during_call.append(session.in_transaction())
            return json.dumps({"description": "d", "field_suggestions": []}) if answers else None

        monkeypatch.setattr(llm_service, "complete", complete)
        row_id = await session.scalar(select(model.id))
        with bound_org(OrgRef(id=DEFAULT_ORG_ID, slug="default")):
            if answers:
                assert (await suggest(session, "describe", row_id, None)).description == "d"
            else:
                with pytest.raises(HTTPException) as refused:
                    await suggest(session, "describe", row_id, None)
                assert refused.value.status_code == 502

    assert open_during_call == [False]
    assert prompts[0].split("Fields:\n")[1].splitlines() == [
        "  - screen (display: Screen, type: string)",
        "  - plan (display: Plan, type: enum, options: free, pro, current description: Paid plan)",
    ]
