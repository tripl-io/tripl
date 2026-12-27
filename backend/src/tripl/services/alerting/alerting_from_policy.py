"""Save-time policy for an email destination's ``From:`` override.

On a multi-tenant instance an organization without its own SMTP relay sends
through the operator relay, where send time ignores custom senders
(``outbound.smtp.email_sender_for``). Rejects storing an override unless the
organization owns its relay (``app_settings_email.relay_is_scope_owned``) so
save and send enforce the same rule. Self-hosted instances are unaffected.
"""

from __future__ import annotations

import uuid

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import tenancy
from tripl.services.settings import app_settings_email, app_settings_service

FROM_NEEDS_OWN_RELAY = (
    "A custom From address is used only when this organization sends through its "
    "own SMTP relay. Configure your own SMTP relay, or leave the From address empty "
    "to use the default sender."
)


async def assert_from_override_allowed(
    session: AsyncSession, org_id: uuid.UUID | None, from_address: str | None
) -> None:
    """Refuse (422) a From: override that send time would ignore."""
    if not from_address or not tenancy.multi_tenant():
        return
    if org_id is not None:
        resolved = await app_settings_service.resolve_for_org(session, org_id)
        if resolved.org_scope is not None and app_settings_email.relay_is_scope_owned(resolved):
            return
    raise HTTPException(status_code=422, detail=FROM_NEEDS_OWN_RELAY)
