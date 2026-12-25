"""``total`` counts the filtered set, whichever filter narrowed it."""

from typing import Any

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_every_filter_narrows_the_total_with_the_page(client: AsyncClient) -> None:
    project = "/api/v1/projects/ev-filter-totals"

    async def post(path: str, body: object) -> Any:
        resp = await client.post(f"{project}{path}", json=body)
        assert resp.is_success, resp.text
        return resp.json() if resp.content else None

    created = await client.post(
        "/api/v1/projects", json={"name": "Totals", "slug": "ev-filter-totals"}
    )
    assert created.status_code == 201, created.text
    type_id = (await post("/event-types", {"name": "t", "display_name": "T"}))["id"]
    other_type = (await post("/event-types", {"name": "o", "display_name": "O"}))["id"]
    platform = {"display_name": "P", "field_type": "enum", "enum_options": ["ios", "ios_beta"]}
    screen = {"display_name": "S", "field_type": "string"}
    definitions = {
        (kind, name): (await post(path, {"name": name, **body}))["id"]
        for kind, path in (("field", f"/event-types/{type_id}/fields"), ("meta", "/meta-fields"))
        for name, body in (("platform", platform), ("screen", screen))
    }

    def stored(kind: str, platform_value: str, screen_value: str) -> list[dict[str, str]]:
        return [
            {f"{kind}_definition_id": definitions[(kind.split("_")[0], name)], "value": value}
            for name, value in (("platform", platform_value), ("screen", screen_value))
        ]

    match = await post(
        "/events",
        {
            "event_type_id": type_id,
            "name": "match",
            "tags": ["checkout"],
            "reviewed": True,
            "status": "in_review",
            "field_values": stored("field", "ios", "home screen"),
            "meta_values": stored("meta_field", "ios", "home screen"),
        },
    )
    await post(
        "/events",
        {
            "event_type_id": type_id,
            "name": "near",
            "field_values": stored("field", "ios_beta", "cart"),
            "meta_values": stored("meta_field", "ios_beta", "cart"),
        },
    )
    await post("/events", {"event_type_id": other_type, "name": "other"})
    await post(f"/events/{match['id']}/comments", {"body": "why?"})

    only_match: list[dict[str, str]] = [
        {"search": "matc"},
        {"status": "in_review"},
        {"tag": "Checkout"},
        {"field_value": "home"},
        {"meta_value": "home"},
        # An enum is matched whole: "ios" is not "ios_beta".
        {"field_filter": "platform=ios"},
        {"meta_filter": "platform=ios"},
        # Free text is matched as a substring.
        {"field_filter": "screen=home"},
        {"meta_filter": "screen=home"},
        {"reviewed": "true"},
        {"has_open_questions": "true"},
    ]
    expected: list[tuple[dict[str, str], set[str]]] = [
        *((params, {"match"}) for params in only_match),
        ({"event_type_id": type_id}, {"match", "near"}),
        ({"has_open_questions": "false"}, {"near", "other"}),
        ({"owner": "none"}, {"match", "near", "other"}),
        ({"owner": "me"}, set()),
        ({"silent_since_days": "1"}, {"match", "near", "other"}),
        ({"active_since_days": "1"}, set()),
        ({"property": "nothing"}, set()),
        ({"field_filter": "missing=x"}, set()),
        ({"meta_filter": "missing=x"}, set()),
    ]
    for params, names in expected:
        resp = await client.get(f"{project}/events", params=params)
        assert resp.status_code == 200, resp.text
        assert {item["name"] for item in resp.json()["items"]} == names, params
        assert resp.json()["total"] == len(names), params
        paged = await client.get(f"{project}/events", params={**params, "limit": 1})
        assert paged.json()["total"] == len(names), params
