"""The connection line a demo source shows, from the engine it runs on."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tripl.config import settings
from tripl.core.demo_warehouse import engine, status

_REASON = "no reader password (set SECRET_KEY or DEMO_WAREHOUSE_READER_PASSWORD)"


@pytest.fixture
def unconfigured_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(status, "warehouse_status", lambda **_: SimpleNamespace(reason=_REASON))


@pytest.mark.usefixtures("unconfigured_reader")
def test_memory_chosen_by_the_operator_reports_no_configuration_problem(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "demo_warehouse_mode", "memory")
    message = engine.connection_message(engine.build_memory_adapter())
    assert message == "Demo warehouse in memory"


@pytest.mark.usefixtures("unconfigured_reader")
def test_memory_as_a_fallback_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "demo_warehouse_mode", "auto")
    message = engine.connection_message(engine.build_memory_adapter())
    assert (
        message == f"Demo warehouse in memory (the PostgreSQL warehouse is not in use: {_REASON})"
    )
