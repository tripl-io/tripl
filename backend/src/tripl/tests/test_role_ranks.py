"""Every role has a rank, and a role without one never passes as within another."""

from __future__ import annotations

from itertools import product

import pytest

from tripl.models.domain_enums import OrganizationRole
from tripl.services.accounts import invitation_project
from tripl.services.projects import project_access


def test_organization_roles_rank_member_admin_owner() -> None:
    ranks = project_access.ORG_ROLE_RANK
    assert set(ranks) == {role.value for role in OrganizationRole}
    assert sorted(ranks, key=ranks.__getitem__) == ["member", "admin", "owner"]


@pytest.mark.parametrize(
    ("role", "inviter_role"),
    list(
        product(
            ["viewer", "editor", "owner", "auditor"], [None, "viewer", "editor", "owner", "guest"]
        )
    ),
)
def test_an_invitation_grants_only_known_roles_within_the_inviters(
    role: str, inviter_role: str | None
) -> None:
    order = ["viewer", "editor", "owner"]
    within = (
        role in order
        and inviter_role in order
        and order.index(role) <= order.index(str(inviter_role))
    )
    assert invitation_project._within(role, inviter_role) is within
