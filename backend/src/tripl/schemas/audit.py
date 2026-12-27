from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel


class AuditEntryResponse(BaseModel):
    """Summary of one audit log entry, without the request ``payload``.

    ``branch_id`` is ``None`` and ``branch_name`` is empty when the write was
    not scoped to a plan branch (for example writes on main or non-branch
    resources such as alerting, scans, or users).
    """

    id: uuid.UUID
    created_at: datetime
    user_id: uuid.UUID | None
    user_email: str
    project_id: uuid.UUID | None
    project_slug: str
    branch_id: uuid.UUID | None
    branch_name: str
    action: str
    target_type: str
    target_id: uuid.UUID | None
    target_name: str

    model_config = {"from_attributes": True}


# ``payload`` can include warehouse hosts and ``base_query`` SQL, so the audit
# router is restricted to organization owners and admins.
class AuditEntryDetailResponse(AuditEntryResponse):
    """One audit entry including the request ``payload`` that produced it.

    Stored secrets are redacted before persistence.
    """

    payload: dict[str, Any]


class AuditListResponse(BaseModel):
    items: list[AuditEntryResponse]
    total: int


class AuditActionGroup(BaseModel):
    """One labelled group of the audit action filter."""

    label: str
    actions: list[str]


class AuditActionCatalog(BaseModel):
    """All recorded audit actions grouped for filtering.

    ``project`` lists actions tied to a project. ``workspace`` lists actions
    without a project (such as data sources, users, instance settings, or
    deleted projects). Each action appears in exactly one group.
    """

    project: list[AuditActionGroup]
    workspace: list[AuditActionGroup]
