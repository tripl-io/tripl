"""HTTP/ASGI helpers for org-qualified URLs.

Rewrites ``/api/v1/orgs/{org}/<rest>`` to ``/api/v1/<rest>`` for prefixes in
:data:`ORG_REWRITE_PREFIXES` and stores the org slug in ASGI scope state under
:data:`ORG_SCOPE_STATE_KEY` (read via :func:`path_org_slug`). Request context
state lives in :mod:`tripl.context`.
"""

from __future__ import annotations

from starlette.requests import HTTPConnection

#: The first path segment after ``/api/v1/`` that the org-qualified form of a
#: URL may carry. ``settings`` is deliberately absent — per-organization settings
#: get real routes of their own under ``/api/v1/orgs/{org}/settings`` — and so
#: are ``project-templates`` (instance-wide), ``auth`` (identity, not tenancy)
#: and ``orgs`` itself.
ORG_REWRITE_PREFIXES: tuple[str, ...] = (
    "projects",
    "activity",
    "audit",
    "data-sources",
    "users",
    "me",
)

#: Key in ``scope["state"]`` (so ``request.state``) holding the org slug taken
#: from an org-qualified URL.
ORG_SCOPE_STATE_KEY = "org_slug"
#: Key in ``scope["state"]`` holding the path as the client sent it.
ORG_ORIGINAL_PATH_STATE_KEY = "org_original_path"


def path_org_slug(conn: HTTPConnection) -> str | None:
    """Return the org slug from an org-qualified URL, or ``None``."""
    state = conn.scope.get("state")
    if not isinstance(state, dict):
        return None
    value = state.get(ORG_SCOPE_STATE_KEY)
    return value if isinstance(value, str) else None
