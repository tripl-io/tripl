"""Importing a tracking plan from a CSV file: the request, the preview, the result."""

from typing import Literal

from pydantic import BaseModel, Field

PlanCsvKind = Literal["event_type", "event", "property", "event_property"]
PlanCsvAction = Literal["create", "update", "skip"]


class PlanCsvImportRequest(BaseModel):
    """The file's text. The size and row limits are checked by the service, so the
    refusal can say which limit was crossed instead of a generic validation error."""

    csv: str


class PlanCsvChange(BaseModel):
    """One thing the import would create, update or leave as it is."""

    line: int = Field(description="The file line that first names this thing (the header is 1).")
    kind: PlanCsvKind
    action: PlanCsvAction
    name: str
    detail: str = ""


class PlanCsvRowError(BaseModel):
    line: int
    message: str


class PlanCsvCounts(BaseModel):
    create: int = 0
    update: int = 0
    skip: int = 0


class PlanCsvPreview(BaseModel):
    rows: int = Field(description="Data rows read, blank lines left out.")
    changes: list[PlanCsvChange]
    errors: list[PlanCsvRowError]
    counts: PlanCsvCounts
    can_apply: bool = Field(
        description="True when the file has no errors and would change something."
    )
    applied: bool = False
