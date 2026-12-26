"""An empty ``source_name`` is no identity: every reader falls through to the name."""

import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from tripl.core.analyzers._event_identity import index_events_by_identity
from tripl.models.data_source import DataSource
from tripl.models.event import Event, EventStatus
from tripl.models.scan_config import ScanConfig
from tripl.models.shadow_event_candidate import SHADOW_STATUS_NEW, ShadowEventCandidate
from tripl.services.events.reconciliation_service import _identity_holder, _not_an_archived_identity
from tripl.services.events.shadow_identity import held_by_catalog_event
from tripl.tests._event_seed import _seed_scan_name_rule
from tripl.tests.conftest import TestSessionLocal


async def _seed(client: AsyncClient, slug: str) -> tuple[uuid.UUID, str, str]:
    project = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert project.status_code == 201, project.text
    event_type = await client.post(
        f"/api/v1/projects/{slug}/event-types", json={"name": "t", "display_name": "T"}
    )
    event = await client.post(
        f"/api/v1/projects/{slug}/events",
        json={"event_type_id": event_type.json()["id"], "name": "tap"},
    )
    assert event.status_code == 201, event.text
    return uuid.UUID(project.json()["id"]), event_type.json()["id"], event.json()["id"]


async def _set_source_name(event_id: str, value: str | None, **columns: object) -> None:
    async with TestSessionLocal() as session:
        await session.execute(
            update(Event)
            .where(Event.id == uuid.UUID(event_id))
            .values(source_name=value, **columns)
        )
        await session.commit()


# (main row, branch row): each spelling of "answers to the name ``tap``".
SPELLINGS = [(main, branch) for main in (None, "", "tap") for branch in (None, "", "tap")]


@pytest.mark.asyncio
async def test_the_open_question_filter_agrees_with_the_count_beside_it(
    client: AsyncClient,
) -> None:
    slug = "identity-questions"
    _project_id, _type_id, main_event = await _seed(client, slug)
    base = f"/api/v1/projects/{slug}"
    branch = (await client.post(f"{base}/branches", json={"name": "b"})).json()["id"]
    listed = await client.get(f"{base}/events", params={"branch": branch})
    [branch_event] = [item["id"] for item in listed.json()["items"]]
    asked = await client.post(f"{base}/events/{main_event}/comments", json={"body": "why?"})
    assert asked.status_code == 201, asked.text

    for main_source, branch_source in SPELLINGS:
        await _set_source_name(main_event, main_source)
        # Without an origin the row pairs by type name and identity.
        await _set_source_name(branch_event, branch_source, origin_id=None)
        resp = await client.get(
            f"{base}/events", params={"branch": branch, "has_open_questions": "true"}
        )
        counts = [(item["id"], item["open_question_count"]) for item in resp.json()["items"]]
        assert counts == [(branch_event, 1)], (main_source, branch_source)


@pytest.mark.asyncio
async def test_a_shadow_candidate_is_held_by_the_name_of_an_event_without_identity(
    client: AsyncClient,
) -> None:
    project_id, type_id, event_id = await _seed(client, "identity-shadow")
    now = datetime.now(UTC)
    async with TestSessionLocal() as session:
        source = DataSource(
            name="wh",
            db_type="clickhouse",
            host="localhost",
            port=9000,
            database_name="db",
            username="u",
            password_encrypted="",
        )
        session.add(source)
        await session.flush()
        config = ScanConfig(
            project_id=project_id,
            data_source_id=source.id,
            name="scan",
            base_query="SELECT 1",
            time_column="time",
        )
        session.add(config)
        await session.flush()
        session.add(
            ShadowEventCandidate(
                project_id=project_id,
                scan_config_id=config.id,
                event_type_id=uuid.UUID(type_id),
                event_name="tap",
                observed_count=1,
                first_seen_at=now,
                last_seen_at=now,
                status=SHADOW_STATUS_NEW,
            )
        )
        await session.commit()

    for source_name, held in ((None, 1), ("", 1), ("tap", 1), ("else", 0)):
        await _set_source_name(event_id, source_name)
        async with TestSessionLocal() as session:
            rows = await session.execute(
                select(ShadowEventCandidate.id).where(held_by_catalog_event())
            )
            assert len(rows.all()) == held, source_name

    for source_name, held in ((None, 1), ("", 1), ("tap", 1), ("else", 0)):
        await _set_source_name(event_id, source_name, status=EventStatus.archived)
        async with TestSessionLocal() as session:
            shown = await session.execute(
                select(ShadowEventCandidate.id).where(_not_an_archived_identity(project_id))
            )
            assert len(shown.all()) == 1 - held, source_name


@pytest.mark.asyncio
async def test_the_identity_holder_falls_through_to_the_name_but_prefers_the_identity(
    client: AsyncClient,
) -> None:
    project_id, type_id, by_name = await _seed(client, "identity-holder")

    async def holder() -> uuid.UUID | None:
        async with TestSessionLocal() as session:
            row = await session.get(Event, uuid.UUID(by_name))
            assert row is not None
            found = await _identity_holder(
                session,
                project_id=project_id,
                branch_id=row.branch_id,
                event_type_id=uuid.UUID(type_id),
                identity="tap",
            )
            return found.id if found is not None else None

    for source_name, held in ((None, True), ("", True), ("tap", True), ("else", False)):
        await _set_source_name(by_name, source_name)
        assert await holder() == (uuid.UUID(by_name) if held else None), source_name

    created = await client.post(
        "/api/v1/projects/identity-holder/events",
        json={"event_type_id": type_id, "name": "other"},
    )
    assert created.status_code == 201, created.text
    by_identity = created.json()["id"]
    await _set_source_name(by_identity, "tap")
    for source_name in (None, ""):
        await _set_source_name(by_name, source_name)
        assert await holder() == uuid.UUID(by_identity), source_name


@pytest.mark.asyncio
async def test_create_and_the_identity_probe_agree_on_who_holds_an_identity(
    client: AsyncClient,
) -> None:
    slug = "identity-create"
    _project_id, type_id, event_id = await _seed(client, slug)
    base = f"/api/v1/projects/{slug}"
    field = await client.post(
        f"{base}/event-types/{type_id}/fields",
        json={"name": "action", "display_name": "Action", "field_type": "string"},
    )
    assert field.status_code == 201, field.text
    await _seed_scan_name_rule(slug, type_id, "{action}")
    item = {
        "event_type_id": type_id,
        "name": "typed",
        "field_values": [{"field_definition_id": field.json()["id"], "value": "tap"}],
    }

    async def held_by_probe() -> list[str]:
        resp = await client.get(
            f"{base}/events/by-names", params={"event_type_id": type_id, "names": "tap"}
        )
        assert resp.status_code == 200, resp.text
        return [holder["event_id"] for holder in resp.json()["items"]]

    for source_name in (None, "", "tap"):
        await _set_source_name(event_id, source_name)
        assert await held_by_probe() == [event_id], source_name
        single = await client.post(f"{base}/events", json=item)
        assert single.status_code == 409, (source_name, single.text)
        bulk = await client.post(f"{base}/events/bulk", json=[item])
        assert bulk.status_code == 409, (source_name, bulk.text)

    await _set_source_name(event_id, "else")
    assert await held_by_probe() == []
    created = await client.post(f"{base}/events", json=item)
    assert created.status_code == 201, created.text


@pytest.mark.parametrize("source_name", [None, ""])
def test_a_scan_adopts_the_name_of_an_event_without_identity(source_name: str | None) -> None:
    unnamed = Event(name="tap", source_name=source_name)
    assert index_events_by_identity([unnamed]) == {"tap": unnamed}
    assert unnamed.source_name == "tap"


@pytest.mark.parametrize("source_name", [None, ""])
def test_an_established_identity_beats_an_adopted_name(source_name: str | None) -> None:
    unnamed = Event(name="tap", source_name=source_name)
    established = Event(name="renamed", source_name="tap")
    assert index_events_by_identity([unnamed, established]) == {"tap": established}
    assert unnamed.source_name == source_name
