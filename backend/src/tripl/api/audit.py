"""The audit trail of one request, for the routers that write it."""

import uuid
from typing import Annotated, Any, Literal, Protocol

from fastapi import Depends, Request
from pydantic import BaseModel

from tripl.api.deps import CurrentUserDep, SessionDep
from tripl.models.audit_log import AuditLog
from tripl.models.project import Project
from tripl.services.audit import audit_service


class Named(Protocol):
    """A target whose row takes its id and name as they are."""

    @property
    def id(self) -> uuid.UUID: ...

    @property
    def name(self) -> str: ...


class Audit:
    """Files rows for the signed-in caller, in the project of the path's ``slug``.

    A dependency of its own next to the route's gate, never instead of it: it
    asks for the caller and demands no role.
    """

    def __init__(self, request: Request, session: SessionDep, user: CurrentUserDep) -> None:
        self._session = session
        self._user = user
        self._slug: str | None = request.path_params.get("slug")

    async def __call__(
        self,
        action: str,
        target: Named | None = None,
        *,
        target_type: str | None = None,
        target_id: uuid.UUID | None = None,
        target_name: str = "",
        payload: BaseModel | dict[str, Any] | None = None,
        project: Project | None = None,
        project_slug: str | None = None,
        organization_id: uuid.UUID | None | Literal[audit_service.BoundOrg.token] = (
            audit_service.BOUND_ORG
        ),
        commit: bool = True,
    ) -> AuditLog:
        """:func:`tripl.services.audit.audit_service.record`, with the request filled in.

        ``target`` gives the id and the name; pass them one by one when the row
        no longer exists or carries its label elsewhere. ``target_type`` is the
        action's first segment unless given. A pydantic ``payload`` is dumped
        whole: a partial update passes its own ``exclude_unset`` dump.
        ``project_slug`` is for a project the path does not name.
        """
        if target is not None:
            target_id, target_name = target.id, target.name
        return await audit_service.record(
            self._session,
            user=self._user,
            action=action,
            target_type=target_type or action.partition(".")[0],
            target_id=target_id,
            target_name=target_name,
            project=project,
            project_slug=project_slug or self._slug,
            payload=payload.model_dump() if isinstance(payload, BaseModel) else payload,
            commit=commit,
            organization_id=organization_id,
        )


AuditDep = Annotated[Audit, Depends()]
