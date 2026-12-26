"""Every filter of the audit feed narrows the page and its total alike."""

from __future__ import annotations

import inspect
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from tripl.models.audit_log import AuditLog
from tripl.models.organization import DEFAULT_ORG_ID
from tripl.models.user import User
from tripl.services.audit import audit_service
from tripl.tests.conftest import TestSessionLocal

MATCHING_USER = uuid.UUID(int=1)
OTHER_USER = uuid.UUID(int=2)
CUT = datetime(2026, 3, 1, tzinfo=UTC)
FILTERS: dict[str, Any] = {
    "project_slug": "shop",
    "action": "event.create",
    "user_id": MATCHING_USER,
    "user_email": "ANN@",
    "since": CUT,
    "until": CUT,
}


def test_every_filter_is_covered_here() -> None:
    parameters = set(inspect.signature(audit_service.list_entries).parameters)
    assert parameters - {"session", "limit", "offset"} == set(FILTERS)


def _entry(*, matching: bool, created_at: datetime) -> AuditLog:
    return AuditLog(
        user_id=MATCHING_USER if matching else OTHER_USER,
        user_email="ann@example.com" if matching else "bob@example.com",
        project_slug="shop" if matching else "blog",
        organization_id=DEFAULT_ORG_ID,
        action="event.create" if matching else "event.delete",
        target_type="event",
        target_name="e",
        payload={},
        created_at=created_at,
    )


@pytest.mark.parametrize("name", FILTERS)
async def test_the_total_counts_what_the_pages_hold(name: str) -> None:
    async with TestSessionLocal() as session:
        for user_id in (MATCHING_USER, OTHER_USER):
            session.add(
                User(id=user_id, email=f"{user_id.int}@example.com", name="U", password_hash="x")
            )
        await session.flush()
        before, after = datetime(2026, 2, 1, tzinfo=UTC), datetime(2026, 4, 1, tzinfo=UTC)
        # Three entries match any one filter, two do not.
        if name == "until":
            before, after = after, before
        session.add_all([_entry(matching=True, created_at=after) for _ in range(3)])
        session.add_all([_entry(matching=False, created_at=before) for _ in range(2)])
        await session.commit()

        everything = await audit_service.list_entries(session)
        assert (len(everything.items), everything.total) == (5, 5)
        whole = await audit_service.list_entries(session, **{name: FILTERS[name]})
        assert (len(whole.items), whole.total) == (3, 3)
        page = await audit_service.list_entries(session, **{name: FILTERS[name]}, limit=2)
        assert (len(page.items), page.total) == (2, 3)
