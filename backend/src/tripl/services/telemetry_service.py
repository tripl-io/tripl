"""Anonymous usage telemetry: one small ping a day.

On by default in Community, off by default in Enterprise; ``TELEMETRY_ENABLED``
says otherwise, and ``DO_NOT_TRACK`` turns it off whatever that says. The API
logs at startup that it is on, and how to turn it off. While it is on, the
``send-telemetry`` beat task POSTs one JSON document a day to
``TELEMETRY_ENDPOINT``. What it holds is everything there is
(``website/docs/run/telemetry.md`` lists it, and **Settings → Platform →
Runtime** shows the last one sent):

* a random instance id, made the first time and kept in ``app_settings``;
* the version, edition and deployment mode;
* which warehouse engines the instance's data sources use;
* bucketed counts — projects, event types, accounts, scans in the last day —
  never the exact number;
* how many days ago the instance first made its id.

Never names, slugs, emails, hosts, queries or warehouse data. A public demo
sends nothing. The request has a short timeout, follows no redirect, and a
failure is logged and forgotten: telemetry never gets in the way.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import __version__, extensions, tenancy
from tripl.config import settings
from tripl.core.bucketing import to_utc
from tripl.models.app_setting import AppSetting
from tripl.models.data_source import DataSource
from tripl.models.event_type import EventType
from tripl.models.project import Project
from tripl.models.scan_job import ScanJob
from tripl.models.user import User
from tripl.services import safe_http

logger = logging.getLogger(__name__)

SETTING_KEY = "telemetry"
SCHEMA_VERSION = 1
TIMEOUT_SECONDS = 5.0
#: Bucket floors: a count is reported as the bucket it falls in, never itself.
_BUCKETS: tuple[tuple[int, str], ...] = (
    (1000, "1000+"),
    (101, "101-1000"),
    (11, "11-100"),
    (1, "1-10"),
    (0, "0"),
)


def bucket(count: int) -> str:
    """``count`` as a range: ``0``, ``1-10``, ``11-100``, ``101-1000`` or ``1000+``."""
    return next(label for floor, label in _BUCKETS if count >= floor)


#: ``Extension.name`` of the commercial ``tripl-enterprise`` package.
ENTERPRISE_EXTENSION = "enterprise"


def edition() -> str:
    """``enterprise`` when the Enterprise package is loaded, else ``community``.

    Any other extension leaves a Community instance Community: it keeps the
    default-on ping and reports its own edition.
    """
    loaded = (extension.name for extension in extensions.extensions())
    return "enterprise" if ENTERPRISE_EXTENSION in loaded else "community"


TELEMETRY_DOCS_URL = "https://docs.tripl.io/run/telemetry"
# Where a trial with telemetry off can say it tried tripl. Owner may later pin one
# thread and swap this constant, and the same literal in README.md and
# website/docs/quick-start.md (a test checks they match).
TRIED_IT_URL = (
    "https://github.com/tripl-io/tripl/discussions/new"
    "?category=show-and-tell&title=I%20tried%20tripl"
)


def inactive_reason() -> str | None:
    """Why nothing is sent, or None when the ping goes out."""
    if settings.do_not_track:
        return "do not track"
    if settings.telemetry_enabled is False:
        return "disabled"
    if settings.telemetry_enabled is None and edition() == "enterprise":
        return "enterprise default"
    # No "empty endpoint" case: configuration cannot produce one (config.py,
    # ``telemetry_endpoint``), so it is not an off switch to offer.
    if tenancy.public_demo():
        return "public demo"
    return None


def log_startup_notice() -> None:
    """Say plainly, once at startup, that the ping is on and how to turn it off.

    With it explicitly off, one INFO line points to the opt-in "I tried it" link
    instead. Other off reasons (DO_NOT_TRACK, Enterprise default, public demo) stay
    silent.
    """
    reason = inactive_reason()
    if reason is not None:
        if reason != "disabled":
            return
        logger.info(
            "Telemetry is off, so tripl cannot tell anyone you tried it. "
            "Tried it? Tell us in one line: %s (or set TELEMETRY_ENABLED=true to "
            "send the anonymous daily ping).",
            TRIED_IT_URL,
        )
        return
    logger.warning(
        "Anonymous usage telemetry is ON: one small ping a day to %s - no names, "
        "emails, hosts, queries or data. What it holds: %s. "
        "Turn it off with TELEMETRY_ENABLED=false (or DO_NOT_TRACK=1) and restart.",
        settings.telemetry_endpoint,
        TELEMETRY_DOCS_URL,
    )


def _operator_row() -> Any:
    return select(AppSetting).where(
        AppSetting.key == SETTING_KEY, AppSetting.organization_id.is_(None)
    )


async def _state(session: AsyncSession, now: datetime) -> AppSetting:
    """The stored state, made (id, first seen) the first time. No commit."""
    row: AppSetting | None = await session.scalar(_operator_row())
    if row is None:
        row = AppSetting(
            key=SETTING_KEY,
            organization_id=None,
            value={"instance_id": str(uuid.uuid4()), "installed_at": now.isoformat()},
        )
        session.add(row)
        await session.flush()
    return row


async def _count(session: AsyncSession, stmt: Any) -> int:
    return int(await session.scalar(stmt) or 0)


async def build_payload(session: AsyncSession, now: datetime) -> dict[str, Any]:
    """Everything one ping holds. Makes the instance id the first time; no commit."""
    state = dict((await _state(session, now)).value or {})
    installed = to_utc(datetime.fromisoformat(str(state.get("installed_at") or now.isoformat())))
    engines = sorted(
        str(engine)
        for engine in (await session.scalars(select(DataSource.db_type).distinct())).all()
    )
    since = now - timedelta(days=1)
    return {
        "schema": SCHEMA_VERSION,
        "instance_id": str(state["instance_id"]),
        "version": __version__,
        "edition": edition(),
        "deployment_mode": settings.deployment_mode,
        "warehouse_engines": engines,
        "projects": bucket(await _count(session, select(func.count(Project.id)))),
        "event_types": bucket(await _count(session, select(func.count(EventType.id)))),
        "users": bucket(await _count(session, select(func.count(User.id)))),
        "scans_last_day": bucket(
            await _count(session, select(func.count(ScanJob.id)).where(ScanJob.created_at >= since))
        ),
        "days_since_install": max(0, (now - installed).days),
    }


def post(endpoint: str, payload: dict[str, Any]) -> bool:
    """POST ``payload``; whether the receiver took it. Never raises. Blocking."""
    try:
        answer = safe_http.send(
            "POST",
            endpoint,
            {"Content-Type": "application/json", "User-Agent": f"tripl/{payload['version']}"},
            json.dumps(payload, sort_keys=True).encode(),
            field="TELEMETRY_ENDPOINT",
            timeout=TIMEOUT_SECONDS,
            max_response_bytes=4096,
        )
    except Exception as exc:  # noqa: BLE001 - telemetry must never fail anything
        logger.info("telemetry.not_sent error=%s", type(exc).__name__)
        return False
    if not 200 <= answer.status < 300:
        logger.info("telemetry.not_sent status=%s", answer.status)
        return False
    return True


async def send(session: AsyncSession, now: datetime | None = None) -> dict[str, Any]:
    """The daily ping: build, POST, remember what was sent. Commits."""
    reason = inactive_reason()
    if reason is not None:
        return {"sent": False, "reason": reason}
    now = now or datetime.now(UTC)
    payload = await build_payload(session, now)
    delivered = await asyncio.to_thread(post, settings.telemetry_endpoint, payload)
    row = await _state(session, now)
    row.value = {
        **dict(row.value or {}),
        "last_payload": payload,
        "last_attempt_at": now.isoformat(),
        "last_delivered": delivered,
    }
    await session.commit()
    return {"sent": delivered}


async def status(session: AsyncSession) -> dict[str, Any]:
    """What the operator sees: on or off, where to, and the last ping. No writes."""
    row: AppSetting | None = await session.scalar(_operator_row())
    value = dict(row.value or {}) if row is not None else {}
    reason = inactive_reason()
    return {
        "enabled": reason is None,
        "reason": reason,
        "endpoint": settings.telemetry_endpoint,
        "instance_id": value.get("instance_id"),
        "last_attempt_at": value.get("last_attempt_at"),
        "last_delivered": value.get("last_delivered"),
        "last_payload": value.get("last_payload"),
    }
