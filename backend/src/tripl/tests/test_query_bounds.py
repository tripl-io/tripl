"""Ceilings on numeric query params and list limits.

An over-ceiling value is a 422 that names the parameter; an in-range value is a 200.
"""

import uuid

import pytest
from httpx import AsyncClient

from tripl.tests._rejections import rejection

SLUG = "bounds"
PROJECT = f"/api/v1/projects/{SLUG}"


@pytest.fixture(autouse=True)
async def _project(client: AsyncClient) -> None:
    resp = await client.post("/api/v1/projects", json={"name": SLUG, "slug": SLUG})
    assert resp.status_code == 201


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        (f"{PROJECT}/overview/kpi-series?days=99999", "query.days: Input should be less than"),
        (
            f"{PROJECT}/overview/top-events?window_hours=99999",
            "query.window_hours: Input should be less than",
        ),
        (f"{PROJECT}/overview/top-events?limit=999999", "query.limit: Input should be less than"),
        # The bound is checked before the data source is loaded, so any id does.
        (
            f"/api/v1/data-sources/{uuid.UUID(int=0)}/stats?window_hours=99999",
            "query.window_hours: Input should be less than",
        ),
        (f"{PROJECT}/events?limit=999999", "query.limit: Input should be less than"),
        ("/api/v1/users?limit=999999", "query.limit: Input should be less than"),
        ("/api/v1/users?offset=-1", "query.offset: Input should be greater than"),
    ],
)
async def test_a_value_out_of_range_is_refused(client: AsyncClient, url: str, reason: str) -> None:
    assert reason in rejection(await client.get(url))


@pytest.mark.parametrize(
    "url",
    [
        f"{PROJECT}/overview/kpi-series?days=30",
        f"{PROJECT}/overview/top-events?window_hours=24&limit=5",
        f"{PROJECT}/events?limit=50&offset=0",
        "/api/v1/users?limit=50&offset=0",
    ],
)
async def test_a_value_in_range_is_accepted(client: AsyncClient, url: str) -> None:
    resp = await client.get(url)
    assert resp.status_code == 200, resp.text
