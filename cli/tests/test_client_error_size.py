"""An API error's text stays short, whatever the request carried.

FastAPI's 422 echoes each failing value under ``input``; a body-level failure
(an explicit null in a PATCH, say) echoes the whole request body. The client
put the JSON detail into the error text whole, so tripl-mcp handed an agent its
own payload back, megabytes at worst, in one tool error. The text now leaves
the echoed ``input`` out and is capped; ``TriplAPIError.detail`` keeps the API's
answer as it came.
"""

from __future__ import annotations

import httpx
import pytest
import respx

from tests.conftest import API_BASE, BASE_URL
from tripl_cli.client import MAX_DETAIL_CHARS, TriplClient
from tripl_cli.errors import TriplAPIError

BIG_PATCH = {"status": None, "field_values": [{"value": "x" * 1000} for _ in range(200)]}
VALIDATION = [
    {
        "type": "value_error",
        "loc": ["body"],
        "msg": "Value error, Field(s) cannot be null: status",
        "input": BIG_PATCH,
    }
]


async def _error_for(status: int, body: object) -> TriplAPIError:
    respx.patch(f"{API_BASE}/projects/s/events/e").mock(
        return_value=httpx.Response(status, json=body)
    )
    with pytest.raises(TriplAPIError) as caught:
        await TriplClient(base_url=BASE_URL, api_key="tk_w_abc").patch(
            "/projects/s/events/e", json_body=BIG_PATCH
        )
    return caught.value


@respx.mock
async def test_a_422_does_not_echo_the_request_back() -> None:
    error = await _error_for(422, {"detail": VALIDATION})

    text = str(error)
    assert "Field(s) cannot be null: status" in text
    assert '"loc": ["body"]' in text
    assert "x" * 100 not in text
    assert len(text) < 1000
    # The structured detail is the API's, untouched.
    assert error.detail == VALIDATION


@respx.mock
@pytest.mark.parametrize("status", [400, 404, 409, 422, 500])
async def test_any_long_detail_is_capped(status: int) -> None:
    error = await _error_for(status, {"detail": "y" * (MAX_DETAIL_CHARS * 5)})

    text = str(error)
    assert len(text) < MAX_DETAIL_CHARS + 300
    assert "characters cut" in text
