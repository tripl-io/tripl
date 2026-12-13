from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from tripl.models.plan_branch import BranchStatus

ReleaseStatusName = Literal["not_seen", "rolling_out", "live", "prerelease"]
EventVerdictName = Literal[
    "arrived", "arrived_late", "too_early", "missing", "not_in_scan", "unknown"
]
ContractSignalKind = Literal["property_drift", "value_drift", "schema_drift", "check_error"]
ScorecardFormat = Literal["json", "markdown"]


class BranchTargetVersionUpdate(BaseModel):
    """Body of ``PUT /branches/{id}/target-version``; null or blank clears it."""

    target_version: str | None = Field(default=None, max_length=500)


class BranchTargetVersionResponse(BaseModel):
    branch_id: uuid.UUID
    target_version: str | None
    # False when no scan has stored a count for a version that matches.
    seen: bool
    warning: str | None = None


class ReleaseScanStatus(BaseModel):
    scan_config_id: uuid.UUID
    scan_name: str
    app_version_column: str
    platform_column: str | None
    status: ReleaseStatusName
    matched_versions: list[str]
    first_seen_at: datetime | None
    live_since: datetime | None
    # Newest stored version bucket of the scan: the clock the 24 hour rule uses.
    latest_bucket: datetime | None


class ReleaseSummary(BaseModel):
    version: str
    status: ReleaseStatusName
    live_since: datetime | None
    branch_count: int
    # Distinct events across the branches whose list is known.
    event_count: int


class ReleaseList(BaseModel):
    items: list[ReleaseSummary]
    total: int


class ScorecardCell(BaseModel):
    scan_config_id: uuid.UUID
    verdict: EventVerdictName
    target_count: int
    # For arrived_late: the earliest later version that carried the event.
    first_version: str | None = None


class ContractSignal(BaseModel):
    """An open stored finding on the event.

    Not proof the release caused it, and it may predate the release: the findings
    are not split by version and drift timestamps are refreshed on each detection.
    """

    kind: ContractSignalKind
    summary: str
    detected_at: datetime | None = None


class CodeLocation(BaseModel):
    path: str
    line: int
    status: str


class ScorecardEvent(BaseModel):
    event_id: uuid.UUID
    event_type_name: str | None
    name: str | None
    # The event is no longer in the plan (deleted after the merge); no verdicts.
    deleted: bool
    branch_id: uuid.UUID
    # Worst verdict across the scans: missing, arrived_late, too_early, arrived, ...
    verdict: EventVerdictName
    cells: list[ScorecardCell]
    # Where the current code sends the event; filled for missing events only.
    in_code: list[CodeLocation] = Field(default_factory=list)
    contract: list[ContractSignal] = Field(default_factory=list)


class ScorecardBranch(BaseModel):
    id: uuid.UUID
    name: str
    status: BranchStatus
    merged_at: datetime | None
    # False when the merged event list was never saved for this branch.
    scope_known: bool


class ScorecardTotals(BaseModel):
    events: int = 0
    arrived: int = 0
    arrived_late: int = 0
    too_early: int = 0
    missing: int = 0
    not_in_scan: int = 0
    unknown: int = 0
    breaks_contract: int = 0


class ScorecardWarning(BaseModel):
    code: Literal[
        "no_version_scan",
        "never_seen",
        "no_branch",
        "scope_unknown",
        "platform_combined",
        "prerelease",
    ]
    message: str


class ReleaseScorecardResponse(BaseModel):
    version: str
    status: ReleaseStatusName
    live_since: datetime | None
    scans: list[ReleaseScanStatus]
    branches: list[ScorecardBranch]
    events: list[ScorecardEvent]
    totals: ScorecardTotals
    warnings: list[ScorecardWarning]
    # Release notes; set only for ``format=markdown``.
    markdown: str | None = None
