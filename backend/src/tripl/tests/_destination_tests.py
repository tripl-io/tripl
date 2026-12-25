"""A destination and a capture of its test send."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient

Posted = list[tuple[str, dict[str, object], dict[str, str] | None]]


def _capture_posts(monkeypatch: pytest.MonkeyPatch) -> Posted:
    from tripl.worker.tasks import alerts

    posted: Posted = []

    def capture_post_json(
        url: str,
        body: dict[str, object],
        headers: dict[str, str] | None = None,
    ) -> dict[str, object] | None:
        posted.append((url, body, headers))
        return None

    monkeypatch.setattr(alerts, "_post_json", capture_post_json)
    return posted


async def _project(client: AsyncClient, slug: str) -> uuid.UUID:
    resp = await client.post(
        "/api/v1/projects",
        json={"name": slug.replace("-", " ").title(), "slug": slug, "description": ""},
    )
    assert resp.status_code == 201, resp.text
    return uuid.UUID(resp.json()["id"])


async def _destination(client: AsyncClient, slug: str, body: dict[str, object]) -> str:
    resp = await client.post(f"/api/v1/projects/{slug}/alert-destinations", json=body)
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])
