"""An invitation may name a project, a role there and a note; adding a member tells them.

* whoever may manage a project's members may invite someone straight into it,
  as a viewer or an editor, never above their own role there; a project of
  another organization is 404;
* the unauthenticated preview shows the project's name and the note, nothing
  else about the project;
* accepting grants the project role and answers the project's Home, for a new
  account and a signed-in one; another address, an expired or revoked link, a
  deleted project and an inviter who lost the right all fail safely;
* the invitation email names the project and quotes the note as plain text;
* adding someone to a project leaves them a notice with the project, the role,
  what tripl is and a link to the project's Home.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, update

from tripl.config import settings
from tripl.main import app
from tripl.models.invitation import Invitation
from tripl.models.notification import Notification
from tripl.models.organization import Organization, OrganizationMember
from tripl.models.project import Project
from tripl.models.project_member import ProjectMember
from tripl.models.subscription import Subscription
from tripl.services import invitation_service, project_access
from tripl.services.first_contact import WHAT_TRIPL_IS
from tripl.tests._tenancy import use_multi_org
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.tasks import alerts_channels

PASSWORD = "Password123!"
API = "/api/v1"
ACME_URL = f"{API}/orgs/acme"
NOTE = "Hi! <b>We</b> look at the checkout events here.\nAsk me anything."


@pytest.fixture(autouse=True)
def _more_organizations(monkeypatch: pytest.MonkeyPatch) -> None:
    use_multi_org(monkeypatch)


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _register(client: AsyncClient, name: str) -> uuid.UUID:
    resp = await client.post(
        f"{API}/auth/register",
        json={"email": f"{name}@example.com", "password": PASSWORD, "name": name},
    )
    assert resp.status_code == 201, resp.text
    return uuid.UUID(resp.json()["id"])


class World:
    def __init__(self) -> None:
        self.root = _client()
        self.alice = _client()
        self.bob = _client()
        self.anon = _client()
        self.root_id = uuid.uuid4()
        self.alice_id = uuid.uuid4()
        self.bob_id = uuid.uuid4()
        self.acme_id = uuid.uuid4()
        self.web_id = uuid.uuid4()

    async def aclose(self) -> None:
        for client in (self.root, self.alice, self.bob, self.anon):
            await client.aclose()


@pytest.fixture
async def world() -> AsyncIterator[World]:
    w = World()
    try:
        w.root_id = await _register(w.root, "root")
        w.alice_id = await _register(w.alice, "alice")
        w.bob_id = await _register(w.bob, "bob")
        created = await w.root.post(f"{API}/orgs", json={"slug": "acme", "name": "Acme"})
        assert created.status_code == 201, created.text
        w.acme_id = uuid.UUID(created.json()["id"])
        project = await w.root.post(f"{ACME_URL}/projects", json={"name": "Web", "slug": "web"})
        assert project.status_code == 201, project.text
        w.web_id = uuid.UUID(project.json()["id"])
        yield w
    finally:
        await w.aclose()


def _token(created: dict[str, Any]) -> str:
    return str(created["accept_path"]).rsplit("/", 1)[-1]


async def _invite(world: World, email: str, **extra: object):
    body: dict[str, object] = {"email": email, "role": "member", **extra}
    return await world.root.post(f"{ACME_URL}/users/invitations", json=body)


async def _project_role(project_id: uuid.UUID, user_id: uuid.UUID) -> str | None:
    async with TestSessionLocal() as session:
        role: str | None = await session.scalar(
            select(ProjectMember.role).where(
                ProjectMember.project_id == project_id, ProjectMember.user_id == user_id
            )
        )
        return role


async def _org_member(world: World, user_id: uuid.UUID, role: str = "member") -> None:
    async with TestSessionLocal() as session:
        session.add(OrganizationMember(organization_id=world.acme_id, user_id=user_id, role=role))
        await session.commit()


async def test_an_invitation_into_a_project_lands_the_new_account_on_its_home(
    world: World,
) -> None:
    created = await _invite(
        world, "newbie@example.com", project_id=str(world.web_id), project_role="editor", note=NOTE
    )
    assert created.status_code == 201, created.text
    invitation = created.json()["invitation"]
    assert invitation["project_id"] == str(world.web_id)
    assert invitation["project_role"] == "editor"
    assert invitation["note"] == NOTE

    preview = await world.anon.get(f"{API}/auth/invitations/{_token(created.json())}")
    assert preview.status_code == 200, preview.text
    # The project by name and the note, nothing more about the project.
    assert preview.json()["project_name"] == "Web"
    assert preview.json()["note"] == NOTE
    assert set(preview.json()) == {
        "email",
        "role",
        "expires_at",
        "inviter_name",
        "organization_name",
        "project_name",
        "note",
    }

    joined = await world.anon.post(
        f"{API}/auth/invitations/{_token(created.json())}/accept", json={"password": PASSWORD}
    )
    assert joined.status_code == 201, joined.text
    assert joined.json()["project_path"] == "/o/acme/p/web/overview"
    new_id = uuid.UUID(joined.json()["id"])
    assert await _project_role(world.web_id, new_id) == "editor"


async def test_a_signed_in_account_accepts_into_the_project(world: World) -> None:
    created = await _invite(world, "alice@example.com", project_id=str(world.web_id))
    assert created.status_code == 201, created.text
    # A viewer unless the inviter says otherwise.
    assert created.json()["invitation"]["project_role"] == "viewer"

    joined = await world.alice.post(
        f"{API}/auth/invitations/{_token(created.json())}/accept", json={}
    )
    assert joined.status_code == 200, joined.text
    assert joined.json()["project_path"] == "/o/acme/p/web/overview"
    assert await _project_role(world.web_id, world.alice_id) == "viewer"


async def test_an_organization_only_invitation_answers_no_project(world: World) -> None:
    created = await _invite(world, "alice@example.com")
    assert created.json()["invitation"]["project_id"] is None
    preview = await world.anon.get(f"{API}/auth/invitations/{_token(created.json())}")
    assert preview.json()["project_name"] is None
    assert preview.json()["note"] is None
    joined = await world.alice.post(
        f"{API}/auth/invitations/{_token(created.json())}/accept", json={}
    )
    assert joined.status_code == 200, joined.text
    assert joined.json()["project_path"] is None


async def test_a_project_of_another_organization_or_unknown_is_not_found(world: World) -> None:
    elsewhere = await world.root.post(f"{API}/projects", json={"name": "Other", "slug": "other"})
    assert elsewhere.status_code == 201, elsewhere.text
    for project_id in (elsewhere.json()["id"], str(uuid.uuid4())):
        refused = await _invite(world, "newbie@example.com", project_id=project_id)
        assert refused.status_code == 404, refused.text
    async with TestSessionLocal() as session:
        assert (await session.scalar(select(Invitation.id))) is None


async def test_the_request_is_validated(world: World) -> None:
    no_project = await _invite(world, "newbie@example.com", project_role="editor")
    assert no_project.status_code == 422
    owner_role = await _invite(
        world, "newbie@example.com", project_id=str(world.web_id), project_role="owner"
    )
    assert owner_role.status_code == 422
    too_long = await _invite(world, "newbie@example.com", note="x" * 501)
    assert too_long.status_code == 422
    # Control characters are dropped; an empty note is none.
    cleaned = await _invite(world, "newbie@example.com", note="  hi\x1b[31m there\x07 ")
    assert cleaned.json()["invitation"]["note"] == "hi[31m there"
    empty = await _invite(world, "other@example.com", note="   ")
    assert empty.json()["invitation"]["note"] is None


async def test_only_a_member_manager_names_a_project_and_never_above_their_role(
    world: World,
) -> None:
    """The service rule, under the owner-only route: a plain member, or a role above."""
    await _org_member(world, world.bob_id)
    async with TestSessionLocal() as session:
        session.add(ProjectMember(project_id=world.web_id, user_id=world.bob_id, role="editor"))
        await session.commit()
    async with TestSessionLocal() as session:
        with pytest.raises(HTTPException) as refused:
            await invitation_service.create_invitation(
                session,
                email="newbie@example.com",
                org_role=invitation_service.OrganizationRole.member,
                organization_id=world.acme_id,
                invited_by_user_id=world.bob_id,
                project_id=world.web_id,
                project_role="viewer",
            )
        assert refused.value.status_code == 403

    # Bob created a project, so he manages its members, as the viewer he now is.
    async with TestSessionLocal() as session:
        session.add(
            Project(
                id=(own := uuid.uuid4()),
                name="Bob's",
                slug="bobs",
                organization_id=world.acme_id,
                created_by_user_id=world.bob_id,
            )
        )
        await session.flush()
        session.add(ProjectMember(project_id=own, user_id=world.bob_id, role="viewer"))
        await session.commit()
    async with TestSessionLocal() as session:
        with pytest.raises(HTTPException) as above:
            await invitation_service.create_invitation(
                session,
                email="newbie@example.com",
                org_role=invitation_service.OrganizationRole.member,
                organization_id=world.acme_id,
                invited_by_user_id=world.bob_id,
                project_id=own,
                project_role="editor",
            )
        assert above.value.status_code == 403
    async with TestSessionLocal() as session:
        invitation, _ = await invitation_service.create_invitation(
            session,
            email="newbie@example.com",
            org_role=invitation_service.OrganizationRole.member,
            organization_id=world.acme_id,
            invited_by_user_id=world.bob_id,
            project_id=own,
            project_role="viewer",
        )
        assert invitation.project_role == "viewer"


async def test_another_address_cannot_accept_and_nothing_is_granted(world: World) -> None:
    created = await _invite(world, "alice@example.com", project_id=str(world.web_id))
    refused = await world.bob.post(
        f"{API}/auth/invitations/{_token(created.json())}/accept", json={}
    )
    assert refused.status_code == 403, refused.text
    assert await _project_role(world.web_id, world.bob_id) is None
    assert await _project_role(world.web_id, world.alice_id) is None


@pytest.mark.parametrize("how", ["expired", "revoked"])
async def test_a_dead_link_grants_nothing(world: World, how: str) -> None:
    created = await _invite(world, "alice@example.com", project_id=str(world.web_id))
    invitation_id = uuid.UUID(created.json()["invitation"]["id"])
    if how == "expired":
        async with TestSessionLocal() as session:
            await session.execute(
                update(Invitation)
                .where(Invitation.id == invitation_id)
                .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
            )
            await session.commit()
    else:
        revoked = await world.root.delete(f"{ACME_URL}/users/invitations/{invitation_id}")
        assert revoked.status_code == 204, revoked.text
    token = _token(created.json())
    assert (await world.anon.get(f"{API}/auth/invitations/{token}")).status_code == 400
    refused = await world.alice.post(f"{API}/auth/invitations/{token}/accept", json={})
    assert refused.status_code == 400, refused.text
    assert await _project_role(world.web_id, world.alice_id) is None


async def test_a_deleted_project_leaves_an_organization_invitation(world: World) -> None:
    created = await _invite(world, "alice@example.com", project_id=str(world.web_id), note=NOTE)
    async with TestSessionLocal() as session:
        await session.execute(delete(Project).where(Project.id == world.web_id))
        await session.commit()
    token = _token(created.json())
    preview = await world.anon.get(f"{API}/auth/invitations/{token}")
    assert preview.status_code == 200, preview.text
    assert preview.json()["project_name"] is None
    joined = await world.alice.post(f"{API}/auth/invitations/{token}/accept", json={})
    assert joined.status_code == 200, joined.text
    assert joined.json()["project_path"] is None
    assert "acme" in [org["slug"] for org in joined.json()["orgs"]]


async def test_an_inviter_who_lost_the_right_grants_only_the_organization(world: World) -> None:
    """Bob, an admin, invites into Web; he is made a plain member before Alice accepts."""
    await _org_member(world, world.bob_id, role="admin")
    created = await world.bob.post(
        f"{ACME_URL}/users/invitations",
        json={"email": "alice@example.com", "project_id": str(world.web_id)},
    )
    assert created.status_code == 201, created.text
    async with TestSessionLocal() as session:
        await session.execute(
            update(OrganizationMember)
            .where(
                OrganizationMember.organization_id == world.acme_id,
                OrganizationMember.user_id == world.bob_id,
            )
            .values(role="member")
        )
        await session.commit()
    joined = await world.alice.post(
        f"{API}/auth/invitations/{_token(created.json())}/accept", json={}
    )
    assert joined.status_code == 200, joined.text
    assert joined.json()["project_path"] is None
    assert await _project_role(world.web_id, world.alice_id) is None


async def test_the_email_names_the_project_and_quotes_the_note(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "smtp_host", "smtp.operator.example.com")
    monkeypatch.setattr(settings, "smtp_from_address", "tripl@operator.example.com")
    monkeypatch.setattr(settings, "app_base_url", "https://tripl.example.com")
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(alerts_channels, "_send_email_message", lambda **kw: sent.append(kw))

    created = await _invite(
        world, "mailed@example.com", project_id=str(world.web_id), project_role="editor", note=NOTE
    )
    assert created.status_code == 201, created.text

    [mail] = sent
    body = mail["body"]
    assert "You will start in the project Web as editor." in body
    # Plain text, quoted line by line: the markup stays literal text.
    assert (
        "root wrote:\n> Hi! <b>We</b> look at the checkout events here.\n> Ask me anything." in body
    )
    assert NOTE not in mail["subject"]


async def test_adding_a_member_leaves_them_a_notice(world: World) -> None:
    await _org_member(world, world.alice_id)
    added = await world.root.post(
        f"{ACME_URL}/projects/web/members", json={"user_id": str(world.alice_id), "role": "editor"}
    )
    assert added.status_code == 201, added.text
    async with TestSessionLocal() as session:
        [notice] = list(
            await session.scalars(
                select(Notification).where(Notification.user_id == world.alice_id)
            )
        )
    assert notice.kind == "project_member_added"
    assert notice.entity_type == "project"
    assert notice.entity_id == world.web_id
    assert notice.title == "You were added to Web as editor"
    assert notice.body == WHAT_TRIPL_IS
    assert notice.url == "/o/acme/p/web/overview"
    assert notice.actor_user_id == world.root_id

    bell = await world.alice.get(f"{ACME_URL}/me/notifications")
    assert bell.status_code == 200, bell.text
    assert [item["title"] for item in bell.json()["items"]] == ["You were added to Web as editor"]


async def test_an_opt_out_row_announces_nothing(world: World) -> None:
    await _org_member(world, world.alice_id)
    added = await world.root.post(
        f"{ACME_URL}/projects/web/members", json={"user_id": str(world.alice_id), "role": "none"}
    )
    assert added.status_code == 201, added.text
    async with TestSessionLocal() as session:
        assert (await session.scalar(select(Notification.id))) is None


async def _event_type(world: World, project_slug: str, name: str) -> uuid.UUID:
    created = await world.root.post(
        f"{ACME_URL}/projects/{project_slug}/event-types",
        json={"name": name, "display_name": name.title()},
    )
    assert created.status_code == 201, created.text
    return uuid.UUID(created.json()["id"])


async def _watched(user_id: uuid.UUID) -> dict[uuid.UUID, list[str]]:
    async with TestSessionLocal() as session:
        rows = await session.scalars(
            select(Subscription).where(
                Subscription.user_id == user_id, Subscription.entity_type == "event_type"
            )
        )
        return {row.entity_id: list(row.reasons or []) for row in rows}


async def test_adding_a_member_subscribes_them_to_event_types_at_once(world: World) -> None:
    await _org_member(world, world.alice_id)
    checkout = await _event_type(world, "web", "checkout")
    signup = await _event_type(world, "web", "signup")
    await _event_type(world, "web", "search")
    added = await world.root.post(
        f"{ACME_URL}/projects/web/members",
        json={
            "user_id": str(world.alice_id),
            "role": "viewer",
            "subscribe_event_type_ids": [str(checkout), str(signup), str(checkout)],
        },
    )
    assert added.status_code == 201, added.text
    assert await _watched(world.alice_id) == {checkout: ["manual"], signup: ["manual"]}


@pytest.mark.parametrize("which", ["unknown", "other_project"])
async def test_an_event_type_outside_the_project_adds_nobody(world: World, which: str) -> None:
    await _org_member(world, world.alice_id)
    if which == "unknown":
        foreign = uuid.uuid4()
    else:
        other = await world.root.post(f"{ACME_URL}/projects", json={"name": "App", "slug": "app"})
        assert other.status_code == 201, other.text
        foreign = await _event_type(world, "app", "purchase")
    own = await _event_type(world, "web", "checkout")
    added = await world.root.post(
        f"{ACME_URL}/projects/web/members",
        json={
            "user_id": str(world.alice_id),
            "role": "viewer",
            "subscribe_event_type_ids": [str(own), str(foreign)],
        },
    )
    assert added.status_code == 422, added.text
    # Refused before anything was written: no member row, no subscription, no notice.
    assert await _project_role(world.web_id, world.alice_id) is None
    assert await _watched(world.alice_id) == {}
    async with TestSessionLocal() as session:
        assert (await session.scalar(select(Notification.id))) is None


async def test_an_opt_out_row_watches_nothing(world: World) -> None:
    await _org_member(world, world.alice_id)
    checkout = await _event_type(world, "web", "checkout")
    added = await world.root.post(
        f"{ACME_URL}/projects/web/members",
        json={
            "user_id": str(world.alice_id),
            "role": "none",
            "subscribe_event_type_ids": [str(checkout)],
        },
    )
    assert added.status_code == 422, added.text
    assert await _watched(world.alice_id) == {}


async def _set_default_project_role(world: World, role: str) -> None:
    async with TestSessionLocal() as session:
        await session.execute(
            update(Organization)
            .where(Organization.id == world.acme_id)
            .values(default_project_role=role)
        )
        await session.commit()


async def _reach(user_id: uuid.UUID, project_id: uuid.UUID) -> str | None:
    async with TestSessionLocal() as session:
        return await project_access._member_role(session, user_id, project_id, fenced=False)


async def test_naming_a_project_never_narrows_the_organization_default(world: World) -> None:
    # Every member already edits Web: an invitation naming it as a viewer must
    # not leave its invitee below a colleague invited without a project.
    await _set_default_project_role(world, "editor")
    created = await _invite(world, "alice@example.com", project_id=str(world.web_id))
    joined = await world.alice.post(
        f"{API}/auth/invitations/{_token(created.json())}/accept", json={}
    )
    assert joined.status_code == 200, joined.text
    assert joined.json()["project_path"] == "/o/acme/p/web/overview"
    assert await _project_role(world.web_id, world.alice_id) is None
    assert await _reach(world.alice_id, world.web_id) == "editor"


async def test_a_project_role_above_the_default_is_still_granted(world: World) -> None:
    await _set_default_project_role(world, "viewer")
    created = await _invite(
        world, "alice@example.com", project_id=str(world.web_id), project_role="editor"
    )
    joined = await world.alice.post(
        f"{API}/auth/invitations/{_token(created.json())}/accept", json={}
    )
    assert joined.status_code == 200, joined.text
    assert await _project_role(world.web_id, world.alice_id) == "editor"


async def test_an_organization_admin_is_told_their_real_role(world: World) -> None:
    await _org_member(world, world.alice_id, role="admin")
    added = await world.root.post(
        f"{ACME_URL}/projects/web/members", json={"user_id": str(world.alice_id), "role": "viewer"}
    )
    assert added.status_code == 201, added.text
    async with TestSessionLocal() as session:
        [notice] = list(
            await session.scalars(
                select(Notification).where(Notification.user_id == world.alice_id)
            )
        )
    assert notice.title == "You were added to Web as owner"


async def test_a_note_keeps_its_spaces_and_joined_emoji(world: World) -> None:
    note = "Bonjour ! See you at 10 am \U0001f469‍\U0001f4bb"
    created = await _invite(world, "newbie@example.com", note=note)
    assert created.json()["invitation"]["note"] == note
    # Direction overrides and other invisible format characters still go.
    hidden = await _invite(world, "other@example.com", note="abc‮def ghi")
    assert hidden.json()["invitation"]["note"] == "abcdefghi"
