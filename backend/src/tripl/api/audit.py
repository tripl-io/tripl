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
        """Record an audit entry for the current request via ``audit_service.record``.

        ``target`` sets the id and name; pass ``target_id`` and ``target_name``
        instead when the row is gone or its label is stored elsewhere.
        ``target_type`` defaults to the first segment of ``action``. A pydantic
        ``payload`` is dumped whole: for a partial update pass an
        ``exclude_unset`` dump, or unsent fields are logged with their defaults.
        ``project_slug`` names a project the path does not.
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
