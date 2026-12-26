from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

from tripl.schemas.time_guards import require_future_instant

DriftAction = Literal["accept", "snooze", "false_positive", "reopen"]


class DriftActionRequest(BaseModel):
    # The triage body every drift kind takes. The inbox has its own base in
    # ``schemas.alerting``: there a null ``muted_until`` is a mute without an end,
    # here a snooze must have one.
    action: DriftAction
    note: str | None = Field(None, max_length=2000)
    snoozed_until: datetime | None = None

    @model_validator(mode="after")
    def validate_snooze(self) -> Self:
        if self.action == "snooze":
            if self.snoozed_until is None:
                raise ValueError("snoozed_until is required when action is snooze")
            # Whether a drift is snoozed is worked out when the row is read, so an
            # end that has already passed would hide it for no time at all.
            self.snoozed_until = require_future_instant(
                self.snoozed_until, field_name="snoozed_until"
            )
        elif self.snoozed_until is not None:
            # A client that sent a date meant to snooze: refused, not discarded.
            raise ValueError("snoozed_until is only meaningful when action is snooze")
        return self
