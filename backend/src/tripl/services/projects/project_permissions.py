"""Fine-grained write permissions inside a project and route-template mapping.

Project editors hold all permissions by default; ``Extension.project_permission_check``
may only revoke individual permissions, never grant new ones. Org owners and
admins bypass permission checks; viewers are refused before this runs.

Matches route path templates, not concrete URLs. Classify every new route: the
fallback, :data:`SETTINGS_MANAGE`, does not fail closed. An editor denied only
``plan.edit`` could still write through an unclassified plan route.
``tests/test_project_access_hooks.py`` fails on an unclassified editor-gated write route.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

PLAN_EDIT = "plan.edit"
PLAN_MERGE = "plan.merge"
CHECK_RUNS_UPLOAD = "check_runs.upload"
COMMENTS_WRITE = "comments.write"
DOCS_EDIT = "docs.edit"
METRICS_MANAGE = "metrics.manage"
ALERTS_MANAGE = "alerts.manage"
DATA_SOURCES_MANAGE = "data_sources.manage"
SETTINGS_MANAGE = "settings.manage"


@dataclass(frozen=True)
class Permission:
    key: str
    label: str
    description: str


PERMISSIONS: tuple[Permission, ...] = (
    Permission(
        PLAN_EDIT,
        "Edit the tracking plan",
        "Events, event types, fields, properties, relations, planned events, branches "
        "and their reviews, reconciliation.",
    ),
    Permission(PLAN_MERGE, "Merge branches", "Merge a branch into the plan, or revert a merge."),
    Permission(
        CHECK_RUNS_UPLOAD,
        "Upload check runs",
        "Recording tripl check runs (tripl check --upload). A check_upload API key may do it "
        "with a viewer's role too.",
    ),
    Permission(COMMENTS_WRITE, "Comment", "Comments on events, screenshots and branches."),
    Permission(DOCS_EDIT, "Edit docs", "The project's notes, folders, translations and sharing."),
    Permission(
        METRICS_MANAGE, "Manage metrics", "The metrics catalog, its previews and chart annotations."
    ),
    Permission(
        ALERTS_MANAGE,
        "Manage alerts",
        "Alert destinations and rules, the alert inbox, monitors, anomaly signals and settings.",
    ),
    Permission(
        DATA_SOURCES_MANAGE,
        "Run data scans",
        "Run or cancel a scan, the project's fact tables, and reading a warehouse's tables "
        "and columns through the project.",
    ),
    Permission(
        SETTINGS_MANAGE,
        "Manage the project",
        "The project's own settings, its members, the search index and demo resets.",
    ),
)

PERMISSION_KEYS: frozenset[str] = frozenset(p.key for p in PERMISSIONS)

_SEGMENT = r"(?:/|$)"

#: ``(pattern over the path after "{slug}", permission)``; the first match wins.
_RULES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), permission)
    for pattern, permission in (
        (r"^/branches/\{branch_id\}/(?:merge|revert)$", PLAN_MERGE),
        (r"/comments" + _SEGMENT, COMMENTS_WRITE),
        (r"^/check-runs" + _SEGMENT, CHECK_RUNS_UPLOAD),
        (r"^/docs" + _SEGMENT, DOCS_EDIT),
        (
            r"^/(?:alert-destinations|alert-deliveries|alert-inbox|monitors|anomalies|signals"
            r"|anomaly-settings)" + _SEGMENT,
            ALERTS_MANAGE,
        ),
        (r"^/(?:metrics|annotations)" + _SEGMENT, METRICS_MANAGE),
        (r"^/(?:scans|fact-tables)" + _SEGMENT, DATA_SOURCES_MANAGE),
        (
            r"^/(?:events|event-types|properties|variables|meta-fields|relations"
            r"|planned-events|duplicates|reconciliation|revisions|branches|ai|plan)" + _SEGMENT,
            PLAN_EDIT,
        ),
        (r"^/(?:members|search|reset|check-run-settings)" + _SEGMENT, SETTINGS_MANAGE),
        (r"^/?$", SETTINGS_MANAGE),
    )
)


def classify(route_path: str) -> str | None:
    """The permission a project route's path template needs; ``None`` when unclassified.

    ``route_path`` is the full template (``/api/v1/projects/{slug}/events``);
    the part after ``{slug}`` decides. A path without ``{slug}`` is ``None``.
    """
    _, sep, rest = route_path.partition("{slug}")
    if not sep:
        return None
    for pattern, permission in _RULES:
        if pattern.search(rest):
            return permission
    return None


def permission_for(route_path: str) -> str:
    """:func:`classify`, falling back to :data:`SETTINGS_MANAGE` (the widest)."""
    return classify(route_path) or SETTINGS_MANAGE
