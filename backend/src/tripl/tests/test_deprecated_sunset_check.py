"""A deprecated event that still arrives after its sunset date raises an alert."""

import uuid
from datetime import UTC, datetime

from tripl.models.alert_destination import AlertDestination
from tripl.models.data_source import DataSource
from tripl.models.event import Event, EventStatus
from tripl.models.project import Project
from tripl.tests._catalog_seed import add_event_type
from tripl.tests._sqlite import add_parents_first
from tripl.tests._sunset_findings import open_sunset_finding
from tripl.worker.tasks.alerts import check_deprecated_sunset_events


def _make_sunset_project(
    session,  # type: ignore[no-untyped-def]
) -> tuple:
    """Return (project, destination) seeded in *session*."""
    project = Project(id=uuid.uuid4(), name="Sunset Project", slug="sunset-proj", description="")
    data_source = DataSource(
        id=uuid.uuid4(),
        name="DS",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    destination = AlertDestination(
        id=uuid.uuid4(),
        project_id=project.id,
        type="slack",
        name="Ops Slack",
        enabled=True,
        webhook_url_encrypted="fake-secret",
    )
    add_parents_first(session, [project, data_source, destination])
    session.commit()
    return project, destination


def test_check_deprecated_sunset_events_fires_when_event_alive_past_sunset(
    monkeypatch, sync_session_factory
) -> None:
    """A deprecated event past its sunset_at with an open ``sunset_overdue``
    finding (the sunset watch saw data in the last 24 hours) triggers a Slack
    message."""
    sent_messages: list[str] = []

    with sync_session_factory() as session:
        project, _destination = _make_sunset_project(session)
        sunset = datetime(2026, 1, 1, tzinfo=UTC)
        last_seen = datetime(2026, 3, 1, tzinfo=UTC)
        event = Event(
            id=uuid.uuid4(),
            project_id=project.id,
            event_type_id=add_event_type(session, project.id).id,
            name="app:old_purchase",
            description="",
            status=EventStatus.deprecated,
            sunset_at=sunset,
            last_seen_at=last_seen,
        )
        session.add(event)
        session.flush()
        session.add(open_sunset_finding(event, at=last_seen))
        session.commit()

    def fake_send_digest(
        *,
        destination,  # type: ignore[no-untyped-def]
        message: str,
        project,  # type: ignore[no-untyped-def]
        email_config,  # type: ignore[no-untyped-def]
        subject_title: str = "Weekly tripl digest",
    ) -> None:
        sent_messages.append(message)

    monkeypatch.setattr(
        "tripl.worker.tasks.alerts_digest._send_digest_to_destination",
        fake_send_digest,
    )

    result = check_deprecated_sunset_events.run()

    assert result["sent"] == 1
    assert len(sent_messages) == 1
    assert "app:old_purchase" in sent_messages[0]
    assert "deprecated" in sent_messages[0].lower() or "sunset" in sent_messages[0].lower()


def test_check_deprecated_sunset_events_silent_when_no_recent_data(
    monkeypatch, sync_session_factory
) -> None:
    """A deprecated event the sunset watch holds no open finding for does NOT fire."""
    sent_messages: list[str] = []

    with sync_session_factory() as session:
        project, _destination = _make_sunset_project(session)
        sunset = datetime(2026, 3, 1, tzinfo=UTC)
        # last_seen before sunset — not overdue
        last_seen = datetime(2026, 2, 1, tzinfo=UTC)
        event = Event(
            id=uuid.uuid4(),
            project_id=project.id,
            event_type_id=add_event_type(session, project.id).id,
            name="app:retired_event",
            description="",
            status=EventStatus.deprecated,
            sunset_at=sunset,
            last_seen_at=last_seen,
        )
        session.add(event)
        session.commit()

    def fake_send_digest(
        *,
        destination,  # type: ignore[no-untyped-def]
        message: str,
        project,  # type: ignore[no-untyped-def]
        email_config,  # type: ignore[no-untyped-def]
        subject_title: str = "Weekly tripl digest",
    ) -> None:
        sent_messages.append(message)

    monkeypatch.setattr(
        "tripl.worker.tasks.alerts_digest._send_digest_to_destination",
        fake_send_digest,
    )

    result = check_deprecated_sunset_events.run()

    assert result["sent"] == 0
    assert sent_messages == []
