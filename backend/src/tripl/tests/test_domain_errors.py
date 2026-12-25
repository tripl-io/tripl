"""Every named refusal carries its own HTTP answer."""

import inspect

import pytest
from fastapi import HTTPException

from tripl.services import (
    fact_table_introspection_service,
    invitation_service,
    org_deletion_service,
    org_group_service,
    org_service,
    password_reset_links,
    user_service,
)
from tripl.services.domain_errors import DomainError

_LOOKUPS = {
    org_group_service.GroupNotFoundError,
    org_group_service.NotAnOrgMemberError,
    org_group_service.NotInGroupError,
    user_service.MemberNotFoundError,
}

_REFUSALS: list[tuple[type[DomainError], int, str]] = [
    (user_service.MemberNotFoundError, 404, "Member not found"),
    (user_service.LastOwnerError, 400, "Cannot remove or demote the last remaining owner"),
    (user_service.OwnerManagementError, 403, "Only an owner can manage owners"),
    (org_service.OrgSlugTakenError, 409, "An organization with slug 'x' already exists"),
    (
        org_service.SelfTransferError,
        400,
        "You already own this organization; pick another member",
    ),
    (
        org_deletion_service.DefaultOrgUndeletableError,
        400,
        "The default organization cannot be deleted",
    ),
    (
        org_deletion_service.ConfirmationMismatchError,
        400,
        "Type the organization's slug exactly to confirm the deletion",
    ),
    (org_group_service.GroupNotFoundError, 404, "Group not found"),
    (
        org_group_service.GroupNameTakenError,
        409,
        "A group named 'x' already exists in this organization",
    ),
    (org_group_service.NotAnOrgMemberError, 404, "Member not found"),
    (org_group_service.AlreadyInGroupError, 409, "Already a member of this group"),
    (org_group_service.NotInGroupError, 404, "Member not found"),
    (
        org_group_service.GroupManagedByScimError,
        409,
        "This group is managed by SCIM provisioning; change it in the identity provider",
    ),
    (password_reset_links.ResetLinkForbiddenError, 403, "x"),
    (
        password_reset_links.UnverifiedAccountError,
        409,
        "This account has not verified its email address, so its password can only be reset "
        "by email.",
    ),
    (
        invitation_service.InvitationEmailMismatchError,
        403,
        "This invitation was sent to a different email address. Sign in with that address to "
        "accept it.",
    ),
    (invitation_service.AlreadyMemberError, 409, "You are already a member of this organization."),
    (
        invitation_service.EmailNotVerifiedError,
        403,
        "Verify your email address before accepting an invitation.",
    ),
    (fact_table_introspection_service.FactTableIntrospectionError, 400, "x"),
    (fact_table_introspection_service.DataSourceNotAvailableError, 404, "x"),
]


@pytest.mark.parametrize(("error", "status", "detail"), _REFUSALS)
def test_a_refusal_answers_for_itself(error: type[DomainError], status: int, detail: str) -> None:
    # Its text is fixed, or the case's own.
    raised = error("x") if not error.detail else error()

    assert isinstance(raised, HTTPException)
    assert (raised.status_code, raised.detail, str(raised)) == (status, detail, detail)
    assert isinstance(raised, LookupError) == (error in _LOOKUPS)


def test_every_refusal_is_listed() -> None:
    def subclasses(cls: type[DomainError]) -> set[type[DomainError]]:
        return {sub for direct in cls.__subclasses__() for sub in {direct, *subclasses(direct)}}

    # Enterprise's own refusals answer to its suite.
    community = {
        cls
        for cls in subclasses(DomainError)
        if inspect.getmodule(cls).__name__.startswith("tripl.")
    }
    assert community == {error for error, _, _ in _REFUSALS}
