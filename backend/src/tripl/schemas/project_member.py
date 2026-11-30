import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from tripl.models.domain_enums import ProjectMemberRole


class ProjectMemberCreate(BaseModel):
    user_id: uuid.UUID
    #: ``none`` opts an organization member out of the project whatever the
    #: organization's default project role; refused (422) for an org owner/admin.
    role: ProjectMemberRole = ProjectMemberRole.viewer
    #: Event types of this project to subscribe the new member to, in the same
    #: request, as if they had pressed Watch on each. Unknown ids, or ids of
    #: another project, are refused (422); empty with a ``none`` role.
    subscribe_event_type_ids: list[uuid.UUID] = Field(default_factory=list, max_length=200)


class ProjectMemberUpdate(BaseModel):
    role: ProjectMemberRole


class ProjectMemberResponse(BaseModel):
    user_id: uuid.UUID
    # ``name`` falls back to the email, the convention every other user-facing
    # response (event-type owners, reviewers) follows for a nameless account.
    name: str
    email: str
    role: ProjectMemberRole
    added_at: datetime
