"""An issued API key for plan checks."""

from __future__ import annotations

from httpx import AsyncClient


async def _issue_key(client: AsyncClient, scope: str, project_slug: str | None) -> str:
    payload: dict[str, object] = {"name": f"{scope}-key", "scope": scope}
    if project_slug is not None:
        payload["project_slug"] = project_slug
    resp = await client.post("/api/v1/me/api-keys", json=payload)
    assert resp.status_code == 201, resp.text
    token = resp.json()["token"]
    assert isinstance(token, str)
    return token


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
