import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class ProjectTrackerConfigUpdate(BaseModel):
    """Partial update for a project's Jira or Linear issue-tracker config.

    ``api_token`` is write-only and holds the API key for ``linear``: ``""``
    clears it, ``null`` or omission keeps it. ``team_id`` applies only to
    ``linear``, which ignores ``base_url``, ``auth_email``, ``project_key`` and
    ``issue_type``. Switching ``tracker_type`` clears the stored token and the
    project key or team id unless the same request sends new ones.
    """

    enabled: bool | None = None
    tracker_type: Literal["jira", "linear"] | None = None
    base_url: str | None = None
    project_key: str | None = None
    auth_email: str | None = None
    api_token: str | None = None
    issue_type: str | None = None
    team_id: str | None = None


class ProjectTrackerConfigResponse(BaseModel):
    """``id``/timestamps are None while the project rides the defaults — the row
    is only materialized on the first PATCH. The token is never returned; only
    ``api_token_set`` signals whether one is stored."""

    id: uuid.UUID | None = None
    project_id: uuid.UUID
    enabled: bool
    tracker_type: str
    base_url: str
    project_key: str
    auth_email: str
    issue_type: str
    # Linear team id; "" unless ``tracker_type`` is ``linear``.
    team_id: str = ""
    api_token_set: bool
    #: Fields left empty on the project and taken from the organization's tracker
    #: defaults: ``base_url``, ``auth_email``, ``api_token`` and ``project_key``
    #: for Jira, ``api_token`` and ``team_id`` for Linear. The Jira site, account
    #: and token are one unit: a project that sets any of them inherits none of
    #: the three.
    inherited_fields: list[str] = []
    created_at: datetime | None = None
    updated_at: datetime | None = None

    model_config = {"from_attributes": True}
