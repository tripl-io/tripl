"""The read-only step-in fence (``api.deps.refuse_step_in_writes``) in isolation.

The end-to-end step-in tests live with the platform console; these pin which
read-shaped POSTs a step-in may still send, so a page it can open does not
half-load.
"""

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from tripl.api import deps
from tripl.api.v1 import metrics
from tripl.middleware.org_context import OrgRef


def _request(method: str, endpoint: Any) -> Request:
    return Request(
        {
            "type": "http",
            "method": method,
            "path": "/",
            "headers": [],
            "route": SimpleNamespace(endpoint=endpoint),
        }
    )


_STEP_IN = OrgRef(id=uuid.uuid4(), slug="acme", step_in_user_id=uuid.uuid4())


@pytest.mark.parametrize(
    "endpoint",
    [
        metrics.query_active_signals,
        metrics.get_events_window_metrics,
        # The Anomalies page's row sparklines: one batch POST that writes nothing.
        metrics.query_signal_series,
    ],
)
def test_a_step_in_may_send_the_read_shaped_posts(endpoint: Any) -> None:
    deps.refuse_step_in_writes(_request("POST", endpoint), _STEP_IN)


def test_a_step_in_is_refused_any_other_write() -> None:
    with pytest.raises(HTTPException) as refused:
        deps.refuse_step_in_writes(_request("POST", metrics.acknowledge_signal), _STEP_IN)
    assert refused.value.status_code == 403
    assert refused.value.detail == deps.STEP_IN_READ_ONLY
