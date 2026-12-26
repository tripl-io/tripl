"""Anonymous usage telemetry (``telemetry_service``).

On by default in Community, off in Enterprise and under DO_NOT_TRACK; on, one
ping a day with nothing that names anyone, counts only as ranges, and the last
one kept for the operator to read. A public demo sends nothing, and a receiver
that is down changes nothing.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.config import settings
from tripl.core import safe_http
from tripl.extensions import Extension, override_extensions
from tripl.models.app_setting import AppSetting
from tripl.services.settings import telemetry_service
from tripl.tests._platform_world import build_world
from tripl.tests._tenancy import use_public_demo
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.app import COMMUNITY_SCHEDULES

pytestmark = pytest.mark.asyncio

STATUS = "/api/v1/platform/settings/telemetry"


class Receiver:
    def __init__(self) -> None:
        self.pings: list[tuple[str, dict[str, Any]]] = []
        self.up = True

    def post(self, endpoint: str, payload: dict[str, Any]) -> bool:
        self.pings.append((endpoint, payload))
        return self.up


@pytest.fixture
def receiver(monkeypatch: pytest.MonkeyPatch) -> Receiver:
    fake = Receiver()
    monkeypatch.setattr(telemetry_service, "post", fake.post)
    return fake


async def _send(now: datetime | None = None) -> dict[str, Any]:
    async with TestSessionLocal() as session:
        return await telemetry_service.send(session, now)


async def _rows() -> list[AppSetting]:
    async with TestSessionLocal() as session:
        return list(await session.scalars(select(AppSetting).where(AppSetting.key == "telemetry")))


def test_counts_are_ranges() -> None:
    assert [telemetry_service.bucket(n) for n in (0, 1, 10, 11, 100, 101, 1000, 5000)] == [
        "0", "1-10", "1-10", "11-100", "11-100", "101-1000", "1000+", "1000+",
    ]  # fmt: skip


class _Enterprise(Extension):
    name = telemetry_service.ENTERPRISE_EXTENSION


def test_the_edition_is_enterprise_only_once_the_enterprise_extension_loads() -> None:
    with override_extensions([]):
        assert telemetry_service.edition() == "community"
    # A third-party or in-house extension does not make an instance Enterprise.
    with override_extensions([Extension()]):
        assert telemetry_service.edition() == "community"
    with override_extensions([Extension(), _Enterprise()]):
        assert telemetry_service.edition() == "enterprise"


async def test_turned_off_nothing_is_sent_or_stored(
    receiver: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "telemetry_enabled", False)
    assert await _send() == {"sent": False, "reason": "disabled"}
    assert receiver.pings == []
    assert await _rows() == []


def test_unset_it_is_on_in_community_and_off_in_enterprise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "telemetry_enabled", None)
    with override_extensions([]):
        assert telemetry_service.inactive_reason() is None
    with override_extensions([_Enterprise()]):
        assert telemetry_service.inactive_reason() == "enterprise default"
        monkeypatch.setattr(settings, "telemetry_enabled", True)
        assert telemetry_service.inactive_reason() is None


def test_a_non_enterprise_extension_keeps_the_community_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "telemetry_enabled", None)
    with override_extensions([Extension()]):
        assert telemetry_service.inactive_reason() is None


def test_do_not_track_wins_over_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "telemetry_enabled", True)
    monkeypatch.setattr(settings, "do_not_track", True)
    assert telemetry_service.inactive_reason() == "do not track"


def test_startup_says_it_is_on_and_how_to_turn_it_off(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(settings, "telemetry_enabled", True)
    with caplog.at_level(logging.WARNING, logger=telemetry_service.__name__):
        telemetry_service.log_startup_notice()
    (record,) = caplog.records
    message = record.getMessage()
    assert "telemetry is ON" in message
    assert "TELEMETRY_ENABLED=false" in message
    assert "DO_NOT_TRACK=1" in message
    assert "https://docs.tripl.io/run/telemetry" in message

    caplog.clear()
    monkeypatch.setattr(settings, "telemetry_enabled", False)
    telemetry_service.log_startup_notice()
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_startup_with_telemetry_off_logs_one_info_line_with_the_tried_it_link(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(settings, "telemetry_enabled", False)
    with caplog.at_level(logging.INFO, logger=telemetry_service.__name__):
        telemetry_service.log_startup_notice()
    (record,) = caplog.records
    assert record.levelno == logging.INFO
    message = record.getMessage()
    assert telemetry_service.TRIED_IT_URL in message
    assert "TELEMETRY_ENABLED=true" in message


async def test_a_ping_names_nobody_and_is_kept_for_the_operator(
    client: AsyncClient, receiver: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "telemetry_enabled", True)
    created = await client.post("/api/v1/projects", json={"name": "Secret shop", "slug": "secret"})
    assert created.status_code == 201, created.text
    first = datetime(2026, 10, 1, tzinfo=UTC)

    assert await _send(first) == {"sent": True}
    assert await _send(first + timedelta(days=3)) == {"sent": True}

    (endpoint, payload), (_, later) = receiver.pings
    assert endpoint == "https://telemetry.tripl.io/v1/ping"
    assert set(payload) == {
        "schema", "instance_id", "version", "edition", "deployment_mode",
        "warehouse_engines", "projects", "event_types", "users", "scans_last_day",
        "days_since_install",
    }  # fmt: skip
    # The suite also runs with the Enterprise package installed.
    assert payload["edition"] == telemetry_service.edition()
    assert payload["projects"] == "1-10"
    assert payload["users"] == "1-10"
    assert payload["days_since_install"] == 0
    assert later["instance_id"] == payload["instance_id"]
    assert later["days_since_install"] == 3
    text = json.dumps(payload)
    for private in ("Secret shop", "secret", "test@example.com", "example.com"):
        assert private not in text

    status = (await client.get(STATUS)).json()
    assert status["enabled"] is True
    assert status["instance_id"] == payload["instance_id"]
    assert status["last_payload"] == later
    assert status["last_delivered"] is True


async def test_a_receiver_that_is_down_changes_nothing(
    receiver: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "telemetry_enabled", True)
    receiver.up = False
    assert await _send() == {"sent": False}
    (row,) = await _rows()
    assert row.value["last_delivered"] is False


def test_posting_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def down(*_args: object, **_kwargs: object) -> None:
        raise OSError("connection refused")

    monkeypatch.setattr(safe_http, "send", down)
    assert telemetry_service.post("https://telemetry.example", {"version": "1"}) is False


async def test_a_public_demo_sends_nothing(
    receiver: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "telemetry_enabled", True)
    use_public_demo(monkeypatch)
    assert await _send() == {"sent": False, "reason": "public demo"}
    assert receiver.pings == []


async def test_only_a_platform_admin_reads_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "telemetry_enabled", False)
    world = await build_world()
    try:
        assert (await world.bob.get(STATUS)).status_code == 403
        status = (await world.operator.get(STATUS)).json()
        assert status == {
            "enabled": False,
            "reason": "disabled",
            "endpoint": "https://telemetry.tripl.io/v1/ping",
            "instance_id": None,
            "last_attempt_at": None,
            "last_delivered": None,
            "last_payload": None,
        }
    finally:
        await world.close()


def test_it_runs_daily() -> None:
    entry = {e.name: e for e in COMMUNITY_SCHEDULES}["send-telemetry"]
    assert entry.task.name == "tripl.worker.tasks.telemetry.send_telemetry"
    assert entry.schedule.hour == frozenset({7})  # type: ignore[union-attr]


def test_startup_off_by_do_not_track_stays_silent(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(settings, "do_not_track", True)
    with caplog.at_level(logging.INFO, logger=telemetry_service.__name__):
        telemetry_service.log_startup_notice()
    assert caplog.records == []


def test_the_tried_it_link_is_the_same_in_the_readme_and_quick_start() -> None:
    root = Path(__file__).resolve().parents[4]
    for doc in ("README.md", "website/docs/quick-start.md"):
        path = root / doc
        if not path.exists():
            pytest.skip(f"{doc} is not in this checkout")
        assert telemetry_service.TRIED_IT_URL in path.read_text()
