"""A scope filter reaches the notes of that scope however many others rank above them."""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from tripl.services.search.search_service import CANDIDATE_WINDOW
from tripl.tests._docs_helpers import create_project, put_doc

_LIMIT = 2


@pytest.mark.parametrize(
    ("scope", "other"), [("project", "organization"), ("organization", "project")]
)
# Past the page, and past the window the ranking keeps.
@pytest.mark.parametrize("others", [2 * _LIMIT + 1, CANDIDATE_WINDOW + 5])
async def test_the_only_note_of_a_scope_is_found(
    client: AsyncClient, scope: str, other: str, others: int
) -> None:
    slug = f"scope-search-{scope}-{others}"
    await create_project(client, slug)
    imported = await client.post(
        f"/api/v1/projects/{slug}/docs/import",
        params={"scope": other},
        json={
            "files": [
                {"path": f"n{index}.md", "content": "# Quokka\n\nquokka quokka"}
                for index in range(others)
            ]
        },
    )
    assert imported.status_code == 200, imported.text
    filler = "Nothing to see here. " * 40
    await put_doc(client, slug, "wanted.md", f"# Notes\n\n{filler}quokka", scope=scope)

    resp = await client.get(
        f"/api/v1/projects/{slug}/docs/search",
        params={"q": "quokka", "scope": scope, "limit": _LIMIT},
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [(item["scope"], item["path"]) for item in body["items"]] == [(scope, "wanted.md")]
    assert (body["total"], body["truncated"]) == (1, False)
