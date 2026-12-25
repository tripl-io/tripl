"""Accounts with a role, and the constants of the route audit."""

from httpx import AsyncClient
from sqlalchemy import select, update

from tripl.models.project_member import ProjectMember
from tripl.models.user import User


async def _register(ac: AsyncClient, email: str) -> AsyncClient:
    resp = await ac.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "Password123!", "name": email},
    )
    assert resp.status_code == 201, resp.text
    return ac


# The instance-era roles, as the tests that predate organization roles name
# them: ``editor`` / ``viewer`` were an instance-wide ceiling. They are now an
# organization ``member`` whose project rows carry that role.
_LEGACY_PROJECT_ROLES = {"editor", "viewer"}


async def _set_role(owner_client: AsyncClient, target_email: str, role: str) -> None:
    """Set ``target_email``'s organization role through ``PATCH /users/{id}``.

    ``role`` is an organization role (owner | admin | member). The legacy
    ``editor`` / ``viewer`` spell "member, and every project row of theirs at
    that role": the API has no instance-wide viewer any more, so the rows are
    rewritten directly, exactly what migration ``c9e1a3b5d7f9`` does once.
    """
    users = await owner_client.get("/api/v1/users")
    assert users.status_code == 200, users.text
    target = next(u for u in users.json() if u["email"] == target_email)
    org_role = "member" if role in _LEGACY_PROJECT_ROLES else role
    resp = await owner_client.patch(f"/api/v1/users/{target['id']}", json={"role": org_role})
    assert resp.status_code == 200, resp.text
    if role in _LEGACY_PROJECT_ROLES:
        from tripl.tests.conftest import TestSessionLocal

        async with TestSessionLocal() as session:
            user_id = await session.scalar(select(User.id).where(User.email == target_email))
            await session.execute(
                update(ProjectMember).where(ProjectMember.user_id == user_id).values(role=role)
            )
            await session.commit()


# Floor for "the walk reached the real API and not just the app-level handlers".
# Every route audit that filters on a gate is vacuous if the walk stalls, so each
# one asserts this first — from here, not from its own literal.
MIN_API_ROUTES = 150

# POSTs that only carry a request body for a read: no state changes, so they are
# deliberately ungated. Shared with the project-scope audit in
# test_project_mutation_authorization.py so both lists cannot drift apart.
READ_LIKE_MUTATING_PATHS = {
    "/api/v1/auth/register",
    "/api/v1/auth/login",
    "/api/v1/auth/logout",
    # Unauthenticated by definition — a logged-out user has no role to gate on.
    # Both shipped while this audit was silently inspecting a single route, so
    # they were never added to the list; they are correct as written.
    "/api/v1/auth/password-reset/request",
    "/api/v1/auth/password-reset/confirm",
    # Redeeming an invitation: an auth endpoint by nature, since the caller has
    # no account yet and therefore no role to gate on. Its authorization is the
    # single-use, expiring, owner-issued token itself, and MINTING one is
    # owner-only with API keys rejected (POST /users/invitations). Rate-limited
    # on its own invitation-accept bucket.
    "/api/v1/auth/invitations/{token}/accept",
    # Email verification (F20 hosted sign-up): mailing a fresh link to one's
    # own address (a browser session only, API keys refused) and redeeming a
    # link, whose single-use token is its own authorization. Neither has a
    # role to gate on: an unverified hosted account has none it may use yet.
    "/api/v1/auth/verify-email/request",
    "/api/v1/auth/verify-email/confirm",
    "/api/v1/projects/{slug}/events/window-metrics",
    "/api/v1/projects/{slug}/anomalies/signals/query",
    # Read-like: row sparklines for a batch of signals; POST only to carry it.
    "/api/v1/projects/{slug}/anomalies/signals/series",
    "/api/v1/projects/{slug}/alert-destinations/{destination_id}/rules/{rule_id}/simulate",
    # Read-like: NL question over the plan; POST only to carry the body.
    "/api/v1/projects/{slug}/ai/ask",
    # Read-like: dependents of a planned change set (GH #257); POST only to
    # carry the change list, and it refuses nothing.
    "/api/v1/projects/{slug}/impact",
    # Read-like: validates a batch of tracking calls against the plan (GH #261,
    # ``tripl check``); POST only to carry up to 5000 items, and it writes
    # nothing. Ungated so a CI job's read-scope key and viewers can call it.
    "/api/v1/projects/{slug}/plan/validate",
    # Read-like: duplicate and naming-lint check for would-be events (GH #265);
    # POST only to carry up to 500 candidates, and it writes nothing. Ungated so
    # a viewer sees the same warning an editor does.
    "/api/v1/projects/{slug}/events/duplicate-check",
}
