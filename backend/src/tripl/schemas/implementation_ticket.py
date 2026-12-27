import uuid
from datetime import datetime

from pydantic import BaseModel


class ImplementationTicketResponse(BaseModel):
    """Read-only tracker ticket created for a merged plan branch.

    ``external_url`` is empty when the tracker did not return an issue key, so
    clients should render plain text instead of a link.
    """

    id: uuid.UUID
    project_id: uuid.UUID
    branch_id: uuid.UUID
    tracker_type: str
    external_id: str | None
    external_key: str | None
    external_url: str
    status: str
    summary: str
    event_ids: list[str]
    created_at: datetime
    updated_at: datetime
    closed_at: datetime | None

    model_config = {"from_attributes": True}
