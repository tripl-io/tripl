"""An id that is not a plain path segment never reaches the wire.

Builders format ids (an agent's ``event_id``, ``branch_id``, ``scan_id``, a
slug) into path templates as they are. ``E/../../branches/B`` became
``/projects/s/branches/B`` once httpx collapsed the dot-segments, so a PATCH
meant for an event went to a branch; a ``?`` or ``#`` changed the query or
fragment; a control character raised ``httpx.InvalidURL``, which is not an
``httpx.HTTPError``, so it escaped both the client's and tripl-mcp's error
mapping and the agent got "Error executing tool". The client now refuses such
a path before sending, with a ``TriplError`` that says which part is wrong.
"""

from __future__ import annotations

import httpx
import pytest
import respx

from tests.conftest import BASE_URL
from tripl_cli.api import events
from tripl_cli.api.request import send
from tripl_cli.client import TriplClient
from tripl_cli.errors import EXIT_USAGE, TriplError, TriplRequestError

BAD_IDS = [
    "E/../../branches/B",
    "..",
    ".",
    "E?branch=MAIN",
    "E#x",
    "E\nX",
    "E X",
    "E%2F..",
    "E\\..\\B",
]


@pytest.mark.parametrize("event_id", BAD_IDS)
async def test_an_id_that_is_not_a_path_segment_is_refused(event_id: str) -> None:
    async with respx.mock(assert_all_called=False) as router:
        route = router.route().mock(return_value=httpx.Response(200, json={}))
        await _refused(event_id)
        assert not route.called


async def _refused(event_id: str) -> None:
    client = TriplClient(base_url=BASE_URL, api_key="tk_w_abc")

    with pytest.raises(TriplRequestError) as caught:
        await send(client, events.update_event("s", event_id, {"name": "x"}, branch="WORK"))

    assert isinstance(caught.value, TriplError)
    assert caught.value.exit_code == EXIT_USAGE
    assert "is not a plain id or slug" in str(caught.value)


@respx.mock
async def test_a_plain_id_is_sent() -> None:
    event_id = "3f1c2b9e-1d2a-4c5b-8e7f-0a1b2c3d4e5f"
    route = respx.patch(f"{BASE_URL}/api/v1/projects/my-proj/events/{event_id}").mock(
        return_value=httpx.Response(200, json={"id": event_id})
    )
    client = TriplClient(base_url=BASE_URL, api_key="tk_w_abc")

    body = await send(client, events.update_event("my-proj", event_id, {}, branch="WORK"))

    assert body == {"id": event_id}
    assert route.called
