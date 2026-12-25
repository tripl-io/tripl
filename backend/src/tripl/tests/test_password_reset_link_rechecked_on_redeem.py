"""A hand-made reset link is vouched for again when it is redeemed, not only when minted.

An owner or admin hands over a link that takes the account over. The rules of
``password_reset_links.issue_for_member`` held when it was minted; if, within
the hour, the minter is removed or demoted, or the account is promoted, made a
platform admin or joins an organization the minter does not manage, the link
would hand over an account its minter may no longer vouch for: a removed admin
back in, or an admin holding an owner's account. The confirm re-applies the
rules and refuses the link as an invalid one.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import update

from tripl.models.user import User
from tripl.tests._password_resets import NEW_PASSWORD, _confirm, _login, _mint, _set_role, _token
from tripl.tests._people import People
from tripl.tests._platform_world import PASSWORD
from tripl.tests._tenancy import use_multi_org
from tripl.tests.conftest import TestSessionLocal

API = "/api/v1"


@pytest.fixture
async def people() -> AsyncIterator[People]:
    crowd = People()
    for name in ("root", "alice", "bob"):
        await crowd.register(name)
    try:
        yield crowd
    finally:
        await crowd.aclose()


async def _bob_mints_for_alice(people: People) -> str:
    """bob, an admin, mints a link for alice, an admin too."""
    await _set_role(people.ids["alice"], "admin")
    await _set_role(people.ids["bob"], "admin")
    minted = await _mint(people["bob"], people.ids["alice"])
    assert minted.status_code == 201, minted.text
    return _token(minted.json())


async def _refused(token: str) -> None:
    assert await _confirm(token) == 400
    assert await _login("alice@example.com", NEW_PASSWORD) == 401
    assert await _login("alice@example.com", PASSWORD) == 200


async def test_the_link_dies_with_its_minters_membership(people: People) -> None:
    token = await _bob_mints_for_alice(people)

    removed = await people["root"].delete(f"{API}/orgs/default/members/{people.ids['bob']}")
    assert removed.status_code == 200, removed.text

    await _refused(token)


async def test_the_link_dies_when_its_minter_is_demoted(people: People) -> None:
    token = await _bob_mints_for_alice(people)
    await _set_role(people.ids["bob"], "member")

    await _refused(token)


async def test_an_admins_link_dies_when_the_account_becomes_an_owner(people: People) -> None:
    token = await _bob_mints_for_alice(people)

    promoted = await people["root"].patch(
        f"{API}/orgs/default/members/{people.ids['alice']}", json={"role": "owner"}
    )
    assert promoted.status_code == 200, promoted.text

    await _refused(token)


async def test_the_link_dies_when_the_account_becomes_a_platform_admin(people: People) -> None:
    token = await _bob_mints_for_alice(people)
    async with TestSessionLocal() as session:
        await session.execute(
            update(User).where(User.id == people.ids["alice"]).values(is_platform_admin=True)
        )
        await session.commit()

    await _refused(token)


async def test_the_link_dies_when_the_account_joins_an_organization_the_minter_does_not_manage(
    people: People, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_multi_org(monkeypatch)
    token = await _bob_mints_for_alice(people)
    created = await people["root"].post(f"{API}/orgs", json={"slug": "acme", "name": "Acme"})
    assert created.status_code == 201, created.text
    await _set_role(people.ids["alice"], "member", uuid.UUID(created.json()["id"]))

    await _refused(token)


async def test_the_link_still_works_when_nothing_changed(people: People) -> None:
    token = await _bob_mints_for_alice(people)
    # A change the minter still vouches for: alice demoted to member.
    await _set_role(people.ids["alice"], "member")

    assert await _confirm(token) == 200
    assert await _login("alice@example.com", NEW_PASSWORD) == 200
