import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

ActivityItemType = Literal["anomaly", "scan", "alert", "event"]
ActivityAction = Literal[
    "detected",
    "pending",
    "running",
    "completed",
    "failed",
    "cancelled",
    "sent",
    "added",
    "updated",
    "implemented",
    "needs_review",
    "archived",
    "seen_in_data",
]
ActivityItemSeverity = Literal["high", "medium", "low"]


class ActivityItemResponse(BaseModel):
    id: str
    project_id: uuid.UUID
    project_slug: str
    project_name: str
    type: ActivityItemType
    severity: ActivityItemSeverity
    action: ActivityAction
    """What happened, read together with ``type``."""
    subject: str
    """The item name (scope, metric, scan, rule or event), without a title stem."""
    next_step: str | None = None
    """An imperative label, set only when someone owes a step."""
    title: str
    detail: str
    occurred_at: datetime
    target_path: str | None = None
    """Where the row opens, deep-linked to the item."""
