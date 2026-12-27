"""Mail an invitation link through the operator's SMTP relay.

Uses operator account mail (:mod:`tripl.services.accounts.account_mail`) so
delivery never depends on the inviting organization's relay. Optional by design:
the create response always returns ``accept_path`` for manual sharing, and SMTP
runs in a FastAPI ``BackgroundTask`` so failures are logged without failing the
request.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.organization import Organization
from tripl.outbound.smtp import EmailConfig
from tripl.services.accounts import account_mail, invitation_service
from tripl.services.accounts.first_contact import WHAT_TRIPL_IS

# First-contact copy mirrored in frontend ``lib/firstContact.ts``;
# ``test_first_contact_mirror.py`` keeps both copies equal. ``WHAT_TRIPL_IS``
# lives in ``first_contact`` because project-addition notices reuse it.
NOTHING_TO_SET_UP = "There is nothing for you to set up."
INVITED_FACTS: tuple[tuple[str, str], ...] = (
    (
        "What it is for you",
        "The reference for your project’s events: what an event means, whether it "
        "is arriving right now, and who owns it. In tripl, press ⌘K (Ctrl+K) to find one.",
    ),
    (
        "What will arrive",
        "Messages in your team’s channel when something breaks in your project’s "
        "events. A quiet day sends nothing.",
    ),
    (
        "What is expected of you",
        "Read what broke. If you know the cause, an editor marks it on the incident in "
        "tripl and a viewer tells an editor. An incident nobody handles stays open.",
    ),
)


@dataclass(frozen=True)
class InvitationMail:
    """One invitation email, ready to send."""

    recipient: str
    organization_name: str
    link: str
    email_config: EmailConfig
    # ``None`` when the inviter cannot be named; the text then says "You were invited".
    inviter_name: str | None = None
    # The organization role granted. An admin or an owner is invited to run
    # tripl, so their email carries only what tripl is, not the member's facts.
    role: str = "member"
    # The project the invitee starts in and their role there, when the
    # invitation names one; and the inviter's plain-text note.
    project_name: str | None = None
    project_role: str | None = None
    note: str | None = None


async def prepare(
    session: AsyncSession,
    *,
    recipient: str,
    organization_id: uuid.UUID,
    accept_path: str,
    inviter_name: str | None = None,
    role: str = "member",
    project_name: str | None = None,
    project_role: str | None = None,
    note: str | None = None,
) -> InvitationMail | None:
    """The mail to send, or ``None`` when the operator has no working SMTP.

    Never the inviting organization's relay: the invitee is not yet a member.
    """
    mail = await account_mail.operator_mail(session)
    if not mail.can_send:
        return None
    organization_name: str = (
        await session.scalar(select(Organization.name).where(Organization.id == organization_id))
    ) or "an organization"
    return InvitationMail(
        recipient=recipient,
        organization_name=organization_name,
        link=mail.link(accept_path),
        email_config=mail.config,
        inviter_name=inviter_name,
        role=role,
        project_name=project_name,
        project_role=project_role,
        note=note,
    )


def _quoted(note: str) -> str:
    """The note as a quoted plain-text block: every line starts with ``> ``.

    The mail is plain text, so nothing in a note is markup; quoting each line
    keeps the inviter's words visibly apart from tripl's own text, so a note
    cannot pass itself off as part of the message around it.
    """
    return "\n".join(f"> {line}".rstrip() for line in note.splitlines())


def build(mail: InvitationMail) -> tuple[str, str]:
    """``(subject, body)`` of ``mail``: who invited you where, what tripl is, the link."""
    who = f"{mail.inviter_name} invited you" if mail.inviter_name else "You were invited"
    subject = (
        f"{mail.inviter_name} invited you to {mail.organization_name} on tripl"
        if mail.inviter_name
        else f"You're invited to {mail.organization_name} on tripl"
    )
    if mail.role in ("admin", "owner"):
        about = f"{WHAT_TRIPL_IS}\n\n"
    else:
        facts = "\n".join(f"{title}: {text}" for title, text in INVITED_FACTS)
        about = f"{WHAT_TRIPL_IS} {NOTHING_TO_SET_UP}\n\n{facts}\n\n"
    start = (
        f"You will start in the project {mail.project_name} as {mail.project_role or 'viewer'}.\n\n"
        if mail.project_name
        else ""
    )
    note = ""
    if mail.note:
        sender = mail.inviter_name or "The person who invited you"
        note = f"{sender} wrote:\n{_quoted(mail.note)}\n\n"
    body = (
        f"{who} to join {mail.organization_name} on tripl.\n\n"
        f"{start}"
        f"{note}"
        f"{about}"
        f"Accept the invitation here (valid for {invitation_service.INVITATION_TTL_HOURS} "
        f"hours):\n{mail.link}\n\n"
        "If you already have a tripl account with this address, sign in first and the "
        "organization is added to it. If you did not expect this, ignore this email.\n"
    )
    return subject, body


def send(mail: InvitationMail) -> None:
    """Send ``mail``. Best-effort: the inviter still has the link."""
    subject, body = build(mail)
    account_mail.send(
        mail.email_config,
        recipient=mail.recipient,
        subject=subject,
        body=body,
        what="invitation",
    )
