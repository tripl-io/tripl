"""Worker startup and schedule regression tests."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from tripl.jobs.schedules import CronSchedule
from tripl.jobs.spec import TaskSpec
from tripl.worker import app as module


def test_schedule_uses_fixed_utc_boundaries() -> None:
    tasks, schedules = module.load_worker_registry()
    assert all(isinstance(entry.schedule, CronSchedule) for entry in schedules.values())
    assert "deliver-audit-webhooks" not in schedules
    assert schedules["check-metrics-due"].schedule.minute == frozenset(range(0, 60, 5))  # type: ignore[union-attr]
    assert schedules["flush-due-alert-digests"].schedule.minute == frozenset(range(60))  # type: ignore[union-attr]
    assert schedules["cleanup-scan-jobs"].task.name == (
        "tripl.worker.tasks.maintenance.cleanup_scan_jobs"
    )
    assert schedules["cleanup-distribution-drifts"].task.name == (
        "tripl.worker.tasks.maintenance.cleanup_distribution_drifts"
    )
    assert all(entry.task.name in tasks for entry in schedules.values())


def test_default_task_retry_delay_is_30_seconds() -> None:
    assert TaskSpec("probe").default_retry_delay == 30


def test_worker_startup_applies_overrides_before_tracing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(module, "apply_startup_service_overrides", lambda: calls.append("settings"))
    monkeypatch.setattr(module, "configure_logging", lambda: calls.append("logging"))
    monkeypatch.setattr(module, "setup_worker_tracing", lambda: calls.append("tracing"))
    module.configure_worker_runtime()
    assert calls == ["settings", "logging", "tracing"]


def test_check_secret_cipher_exits_on_runtime_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module, "check_cipher", Mock(side_effect=RuntimeError("bad cipher")))
    with pytest.raises(SystemExit) as exc:
        module.check_secret_cipher()
    assert exc.value.code == 1
