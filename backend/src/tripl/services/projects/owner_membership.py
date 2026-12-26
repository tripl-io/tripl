"""Guard for the ``owner_id`` an event or a metric is assigned to."""

import uuid
from collections.abc import Iterable

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.services.projects.project_access import members_among

OWNER_NOT_A_MEMBER_DETAIL = "Owner must be a member of this project"


async def require_project_member_owners(
    session: AsyncSession, project_id: uuid.UUID, owner_ids: Iterable[uuid.UUID | None]
) -> None:
    """422 unless every non-null id in ``owner_ids`` is a member of ``project_id``.

    Unknown users and users outside the project get the same answer, so the
    response never says whether a user id exists; ``None`` (clearing the owner)
    always passes.
    """
    wanted = {owner_id for owner_id in owner_ids if owner_id is not None}
    if not wanted:
        return
    if wanted - await members_among(session, project_id, wanted):
        raise HTTPException(status_code=422, detail=OWNER_NOT_A_MEMBER_DETAIL)
