"""Releases: which version a plan branch ships in, and how that version is doing.

Two reads. The target version itself is set from the tripl UI or the API
(``PUT /branches/{id}/target-version``); like the other branch writes it has no
builder here, because neither the CLI nor ``tripl-mcp`` writes to a branch.

The version travels as a QUERY parameter, not a path segment: ``TriplClient``
refuses ``/ ? #`` inside a path segment, and ``+`` (build metadata) is common in
version strings.
"""

from __future__ import annotations

from tripl_cli.api.request import ApiRequest

LIST = "/projects/{slug}/releases"
SCORECARD = "/projects/{slug}/releases/scorecard"

ENDPOINTS: tuple[tuple[str, str], ...] = (("get", LIST), ("get", SCORECARD))

# The route's own bound on a version string (``plan_branches.target_version``).
VERSION_MAX_LENGTH = 500

FORMATS = ("json", "markdown")


def list_releases(slug: str) -> ApiRequest:
    """Answers ``{items, total}``: each release with its status, newest first.

    No CLI verb reads it yet; the UI and API clients do.
    """
    return ApiRequest("GET", LIST.format(slug=slug))


def get_scorecard(
    slug: str,
    version: str,
    *,
    branch_id: str | None = None,
    fmt: str | None = None,
) -> ApiRequest:
    """One release's scorecard.

    ``branch_id`` narrows the event list to one plan branch's merge; left off, it
    covers every open or merged branch that declares this version. ``fmt``
    ``markdown`` also fills the response's ``markdown`` field with release notes.
    ``None`` members are dropped by the client, which leaves the parameter off
    so the server applies its own default.
    """
    return ApiRequest(
        "GET",
        SCORECARD.format(slug=slug),
        params={"version": version, "branch_id": branch_id, "format": fmt},
    )
