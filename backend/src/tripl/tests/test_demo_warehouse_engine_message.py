"""The connection line a demo source shows, from the engine it runs on."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from tripl.config import settings
from tripl.core.demo_warehouse import engine, rows, status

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


def test_stale_writer_reason_names_the_worker_not_beat() -> None:
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    reason = status._not_ready_reason(
        now,
        reader_configured=True,
        model_version=rows.MODEL_VERSION,
        written_through=now - status.STALE_AFTER - timedelta(minutes=1),
        oldest=now - status.READY_HISTORY - timedelta(days=1),
    )
    assert reason is not None
    assert "beat" not in reason.lower()
    assert "worker" in reason.lower()
