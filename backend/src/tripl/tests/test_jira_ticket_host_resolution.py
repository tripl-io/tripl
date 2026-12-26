"""A Jira site that does not resolve is retried, never silently skipped."""

import socket
import uuid

import pytest
from sqlalchemy import select

import tripl.alerting_validation as av
from tripl.crypto import encrypt_value
from tripl.models.implementation_ticket import ImplementationTicket
from tripl.models.project import Project
from tripl.models.project_tracker_config import ProjectTrackerConfig
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.tasks import implementation_tickets as impl_tasks

PUBLIC = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
PRIVATE = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 0))]


async def _create(*, base_url: str = "https://example.atlassian.net") -> None:
    project_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(Project(id=project_id, name="Dns", slug="dns", description=""))
        session.add(
            ProjectTrackerConfig(
                project_id=project_id,
                enabled=True,
                tracker_type="jira",
                base_url=base_url,
                project_key="ENG",
                auth_email="alice@example.com",
                api_token_encrypted=encrypt_value("api-token-1"),
                issue_type="Task",
            )
        )
        await session.commit()
    async with TestSessionLocal() as session:
        await impl_tasks._create_ticket(session, str(project_id), str(uuid.uuid4()), [], "summary")


async def _ticket_count() -> int:
    async with TestSessionLocal() as session:
        return len((await session.execute(select(ImplementationTicket))).scalars().all())


@pytest.mark.asyncio
@pytest.mark.parametrize("errno", [socket.EAI_AGAIN, socket.EAI_FAIL, socket.EAI_NONAME])
# 0: the config validation; 1: the re-check right before the outbound call.
@pytest.mark.parametrize("lookups_before_failure", [0, 1])
async def test_a_failed_lookup_is_transient(
    monkeypatch: pytest.MonkeyPatch, errno: int, lookups_before_failure: int
) -> None:
    lookups = 0

    def getaddrinfo(host: str, *args: object, **kwargs: object):
        nonlocal lookups
        lookups += 1
        if lookups > lookups_before_failure:
            raise socket.gaierror(errno, "resolver failure")
        return PUBLIC

    monkeypatch.setattr(av.socket, "getaddrinfo", getaddrinfo)

    with pytest.raises(impl_tasks.TransientTrackerError):
        await _create()
    assert await _ticket_count() == 0


@pytest.mark.asyncio
async def test_a_failed_lookup_during_the_create_request_is_transient(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A redirect hop runs the guard from inside the POST."""
    monkeypatch.setattr(av.socket, "getaddrinfo", lambda *a, **k: PUBLIC)
    monkeypatch.setattr(
        "tripl.outbound.trackers.find_jira_issue_by_label", lambda *a, **k: (None, None)
    )

    def post(url: str, body: object, headers: object = None) -> None:
        raise av.HostResolutionError("Redirect target host could not be resolved")

    monkeypatch.setattr("tripl.outbound.http.post_json", post)

    with pytest.raises(impl_tasks.TransientTrackerError):
        await _create()
    assert await _ticket_count() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "base_url",
    ["https://10.0.0.1", "https://internal.example.com", "http://example.atlassian.net", ""],
)
async def test_an_invalid_site_is_still_skipped(
    monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    monkeypatch.setattr(av.socket, "getaddrinfo", lambda *a, **k: PRIVATE)

    await _create(base_url=base_url)

    assert await _ticket_count() == 0
