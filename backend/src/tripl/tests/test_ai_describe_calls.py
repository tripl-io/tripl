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


@pytest.mark.asyncio
async def test_ask_plan_ends_its_transaction_before_the_model_call(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _seed(client)
    config = replace(env_ai_config(), ai_enabled=True, ai_api_key="key")

    async def get_config(_session: object, *, org_id: uuid.UUID) -> AiConfig:
        return config

    monkeypatch.setattr(app_settings_service, "get_ai_config", get_config)
    open_during_call: list[bool] = []

    async with TestSessionLocal() as session:

        def complete(_system: str, _prompt: str, **_kwargs: object) -> str:
            open_during_call.append(session.in_transaction())
            return "answer"

        monkeypatch.setattr(llm_service, "complete", complete)
        with bound_org(OrgRef(id=DEFAULT_ORG_ID, slug="default")):
            resp = await ai_service.ask_plan(session, "describe", "what events?", None)

    assert resp.answer == "answer"
    assert open_during_call == [False]


@pytest.mark.asyncio
async def test_ask_plan_labels_variable_values_as_column_samples(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tripl.schemas.search import SearchEventVariableValue, SearchResponse, SearchResult
    from tripl.services.search import search_service

    await _seed(client)
    config = replace(env_ai_config(), ai_enabled=True, ai_api_key="key")

    async def get_config(_session: object, *, org_id: uuid.UUID) -> AiConfig:
        return config

    async def fake_search(*_args: object, **_kwargs: object) -> SearchResponse:
        return SearchResponse(
            query="login",
            total=1,
            semantic_used=False,
            items=[
                SearchResult(
                    id=uuid.uuid4(),
                    entity_type="event",
                    entity_id=uuid.uuid4(),
                    title="Login",
                    route_path="/p/describe/events",
                    score=1.0,
                    variable_values=[
                        SearchEventVariableValue(
                            id=uuid.uuid4(),
                            variable_id=uuid.uuid4(),
                            variable_name="user_id",
                            field_definition_id=uuid.uuid4(),
                            field_name="user_id",
                            field_display_name="User ID",
                            source_column="user_id",
                            value_kind="high",
                            observed_count=5,
                            values=["u1", "u2"],
                        )
                    ],
                )
            ],
        )

    prompts: list[str] = []

    def complete(_system: str, prompt: str, **_kwargs: object) -> str:
        prompts.append(prompt)
        return "ok"

    monkeypatch.setattr(app_settings_service, "get_ai_config", get_config)
    monkeypatch.setattr(search_service, "search_project", fake_search)
    monkeypatch.setattr(llm_service, "complete", complete)

    async with TestSessionLocal() as session:
        with bound_org(OrgRef(id=DEFAULT_ORG_ID, slug="default")):
            await ai_service.ask_plan(session, "describe", "login", None)

    assert len(prompts) == 1
    assert (
        "Variable [user_id] (sampled from column 'user_id', may include other events' values): "
        "u1, u2"
    ) in prompts[0]


@pytest.mark.asyncio
async def test_settings_probes_end_transaction_before_outbound_call(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tripl.api.v1 import org_settings, platform_settings
    from tripl.models.domain_enums import OrganizationRole
    from tripl.models.organization import Organization
    from tripl.models.user import User
    from tripl.schemas.app_settings import AiSettingsTestRequest, EmailSettingsTestRequest
    from tripl.services.orgs.org_resolution import ManagedOrg
    from tripl.services.settings import email_test_send

    await _seed(client)
    monkeypatch.setattr(app_settings_service.settings, "ai_enabled", True)
    monkeypatch.setattr(app_settings_service.settings, "ai_api_key", "key")
    monkeypatch.setattr(app_settings_service.settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(app_settings_service.settings, "smtp_from_address", "tripl@example.com")

    open_during_call: list[tuple[str, bool]] = []
    async with TestSessionLocal() as session:
        user = await session.scalar(select(User))
        assert user is not None
        org_row = await session.get(Organization, DEFAULT_ORG_ID)
        assert org_row is not None
        org = ManagedOrg.of(org_row, OrganizationRole.owner.value)

        def fake_complete(_system: str, _prompt: str, **_kwargs: object) -> str:
            open_during_call.append(("ai", session.in_transaction()))
            return "ok"

        def fake_send(*, email_config: object, recipient: str) -> None:
            open_during_call.append(("email", session.in_transaction()))

        monkeypatch.setattr(llm_service, "complete", fake_complete)
        monkeypatch.setattr(email_test_send, "send_test_email", fake_send)

        await org_settings.test_org_ai_settings(
            session, user, org, AiSettingsTestRequest(prompt="ping")
        )
        await org_settings.test_org_email_settings(
            session, user, org, EmailSettingsTestRequest(recipient="a@example.com")
        )
        await platform_settings.test_platform_ai_settings(
            session, user, AiSettingsTestRequest(prompt="ping")
        )
        await platform_settings.test_platform_email_settings(
            session, user, EmailSettingsTestRequest(recipient="a@example.com")
        )

    assert open_during_call == [
        ("ai", False),
        ("email", False),
        ("ai", False),
        ("email", False),
    ]


@pytest.mark.asyncio
async def test_embedding_callers_end_transaction_before_outbound_call(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tripl.models.project import Project
    from tripl.services.events import duplicate_service
    from tripl.services.orgs import org_settings_service
    from tripl.services.search import embedding_service

    await _seed(client)
    monkeypatch.setattr(app_settings_service.settings, "search_embeddings_enabled", True)
    monkeypatch.setattr(app_settings_service.settings, "search_embedding_api_key", "key")
    open_during_call: list[tuple[str, bool]] = []

    async with TestSessionLocal() as session:
        project_id = await session.scalar(select(Project.id))
        assert project_id is not None

        def fake_embed(texts: list[str], **_kwargs: object) -> list[list[float]]:
            open_during_call.append(("duplicate_embed", session.in_transaction()))
            return [[0.1] for _ in texts]

        def fake_probe(_config: object) -> None:
            open_during_call.append(("org_embed_probe", session.in_transaction()))

        monkeypatch.setattr(duplicate_service, "embed_texts", fake_embed)
        monkeypatch.setattr(embedding_service, "probe_embedding_dimensions", fake_probe)

        await duplicate_service._embed_candidates(session, project_id, ["opened"])
        await org_settings_service._check_embedding_dimensions(
            session,
            uuid.uuid4(),
            {
                "search_embeddings_enabled": True,
                "search_embedding_api_key": "key",
                "search_embedding_base_url": "https://api.example.com/v1",
            },
        )

    assert open_during_call == [
        ("duplicate_embed", False),
        ("org_embed_probe", False),
    ]
