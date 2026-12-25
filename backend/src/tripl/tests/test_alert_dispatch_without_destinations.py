"""A project with nowhere to send runs no candidate query."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from tripl.worker.tasks.metrics import dispatch

_CANDIDATE_GETTERS = sorted(
    name
    for name in vars(dispatch)
    if name.startswith("_get_") and ("candidates" in name or "anomalies" in name)
)


def test_no_candidate_is_queried_without_an_enabled_destination(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert len(_CANDIDATE_GETTERS) >= 9

    def queried(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("candidates queried for a project with no destination")

    for name in _CANDIDATE_GETTERS:
        monkeypatch.setattr(dispatch, name, queried)
    monkeypatch.setattr(dispatch, "_load_enabled_alert_destinations", lambda *_args: [])
    config: Any = type("Config", (), {"project_id": uuid.uuid4()})()

    assert dispatch._prepare_alert_deliveries(None, config, scan_job_id=None) == []  # type: ignore[arg-type]
