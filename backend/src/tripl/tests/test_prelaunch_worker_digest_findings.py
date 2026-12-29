"""The weekly digest counts what the product's pages count.

* "Deprecated events still receiving data" reads the sunset watch's open
  ``sunset_overdue`` findings so the count drops once data stops. An open working
  branch changes nothing: the count describes the live plan.
* "Missing events (implemented or live, no data)" uses ``core.dead_events``,
  the rule Govern -> Reconciliation -> Missing events lists by, so a never-seen
  event gets the same grace on both.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

import tripl.worker.app  # noqa: F401
from tripl.core.dead_events import DEAD_EVENT_DAYS, dead_event_clause
from tripl.crypto import encrypt_value
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.data_source import DataSource
from tripl.models.event import Event, EventStatus
from tripl.models.event_metric import EventMetric
from tripl.models.event_type import EventType
from tripl.models.lifecycle_finding import LifecycleFinding, LifecycleFindingKind
from tripl.models.plan_branch import BranchKind, BranchStatus, PlanBranch
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.services.events import health_weights
from tripl.tests._alert_digests import slack_post
from tripl.tests._sunset_findings import open_sunset_finding
from tripl.worker.tasks import lifecycle as lifecycle_tasks
from tripl.worker.tasks.alerts import send_weekly_plan_digest
from tripl.worker.tasks.alerts_messages import _build_plan_digest_message

_NOW = datetime(2026, 9, 27, 6, 0, tzinfo=UTC)


def _seed_project(session: Session) -> tuple[Project, EventType, ScanConfig]:
    project = Project(
        id=uuid.uuid4(), name="Checkout", slug=f"checkout-{uuid.uuid4().hex[:8]}", description=""
    )
    data_source = DataSource(
        id=uuid.uuid4(),
        name=f"DS {uuid.uuid4().hex[:8]}",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    event_type = EventType(
        id=uuid.uuid4(), project_id=project.id, name="track", display_name="Track", description=""
    )
    session.add_all([project, data_source, event_type])
    config = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=data_source.id,
        project_id=project.id,
        event_type_id=event_type.id,
        name="Scan",
        base_query="SELECT time, event_name FROM events",
        time_column="time",
        interval="1h",
    )
    session.add(config)
    session.commit()
    return project, event_type, config


def _add_event(
    session: Session,
    project: Project,
    event_type: EventType,
    name: str,
    *,
    status: EventStatus,
    **extra: Any,
) -> Event:
    event = Event(
        id=uuid.uuid4(),
        project_id=project.id,
        event_type_id=event_type.id,
        name=name,
        description="",
        status=status.value,
        **extra,
    )
    session.add(event)
    session.commit()
    return event


def _digest_count(message: str, label: str) -> int:
    match = re.search(rf"^- {re.escape(label)}: (\d+)$", message, re.MULTILINE)
    assert match is not None, f"the digest no longer carries its {label!r} line:\n{message}"
    return int(match.group(1))


def _sunset_digest_count(session: Session, project: Project, now: datetime) -> int:
    message = _build_plan_digest_message(session, project=project, now=now)
    return _digest_count(message, "Deprecated events still receiving data")


# --------------------------------------------------------------------------- #
# Deprecated events still receiving data
# --------------------------------------------------------------------------- #


def test_the_weekly_digest_sunset_count_drops_once_the_data_stops(sync_session: Session) -> None:
    """Against the real sweep: the weekly digest count clears once traffic stops."""
    project, event_type, config = _seed_project(sync_session)
    old = _add_event(
        sync_session,
        project,
        event_type,
        "old_checkout",
        status=EventStatus.deprecated,
        sunset_at=_NOW - timedelta(days=30),
        last_seen_at=_NOW - timedelta(hours=2),
    )
    sync_session.add(
        EventMetric(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            event_id=old.id,
            event_type_id=None,
            bucket=_NOW - timedelta(hours=2),
            count=1240,
        )
    )
    sync_session.commit()

    lifecycle_tasks.compute_lifecycle_findings(sync_session, now=_NOW)
    sync_session.commit()

    assert _sunset_digest_count(sync_session, project, _NOW) == 1

    # Two days on with no new buckets: the sweep resolves the finding, and the
    # digest count follows it.
    quiet = _NOW + timedelta(days=2)
    lifecycle_tasks.compute_lifecycle_findings(sync_session, now=quiet)
    sync_session.commit()

    sync_session.expire_all()
    still_past_sunset = sync_session.get(Event, old.id)
    assert still_past_sunset is not None
    assert still_past_sunset.last_seen_at is not None
    assert still_past_sunset.sunset_at is not None
    assert still_past_sunset.last_seen_at > still_past_sunset.sunset_at
    assert _sunset_digest_count(sync_session, project, quiet) == 0


def test_a_resolved_finding_is_not_counted(sync_session: Session) -> None:
    """``last_seen_at > sunset_at`` alone is not "still receiving data"."""
    project, event_type, _config = _seed_project(sync_session)
    event = _add_event(
        sync_session,
        project,
        event_type,
        "old_signup",
        status=EventStatus.deprecated,
        sunset_at=_NOW - timedelta(days=60),
        last_seen_at=_NOW - timedelta(days=10),
    )
    finding = open_sunset_finding(event, at=_NOW - timedelta(days=12))
    finding.resolved_at = _NOW - timedelta(days=9)
    sync_session.add(finding)
    sync_session.commit()

    assert _sunset_digest_count(sync_session, project, _NOW) == 0


@pytest.mark.parametrize(
    "plan_edit",
    [
        {"status": EventStatus.archived.value},
        {"sunset_at": _NOW + timedelta(days=14)},
        {"sunset_at": None},
    ],
    ids=["retired", "sunset-moved-out", "sunset-cleared"],
)
def test_a_finding_the_plan_has_moved_past_is_not_counted(
    sync_session: Session, plan_edit: dict[str, object]
) -> None:
    """A plan edit after the morning sweep takes effect before the next one."""
    project, event_type, _config = _seed_project(sync_session)
    event = _add_event(
        sync_session,
        project,
        event_type,
        "old_cart",
        status=EventStatus.deprecated,
        sunset_at=_NOW - timedelta(days=3),
        last_seen_at=_NOW - timedelta(hours=1),
    )
    sync_session.add(open_sunset_finding(event, at=_NOW))
    sync_session.commit()
    assert _sunset_digest_count(sync_session, project, _NOW) == 1

    sync_session.execute(update(Event).where(Event.id == event.id).values(**plan_edit))
    sync_session.commit()

    assert _sunset_digest_count(sync_session, project, _NOW) == 0


def test_only_sunset_overdue_findings_count(sync_session: Session) -> None:
    """A silent successor is a lifecycle finding too, but not "still receiving data"."""
    project, event_type, _config = _seed_project(sync_session)
    event = _add_event(
        sync_session,
        project,
        event_type,
        "old_search",
        status=EventStatus.deprecated,
        sunset_at=_NOW - timedelta(days=3),
    )
    sync_session.add(
        LifecycleFinding(
            id=uuid.uuid4(),
            project_id=project.id,
            event_id=event.id,
            kind=LifecycleFindingKind.successor_silent.value,
            first_seen_at=_NOW,
            last_seen_at=_NOW,
            resolved_at=None,
            successor_volume_7d=0,
        )
    )
    sync_session.commit()

    assert _sunset_digest_count(sync_session, project, _NOW) == 0


def _overdue_event_copied_to_a_branch(session: Session) -> Project:
    """An overdue main event and its copy on an open working branch.

    Opening a branch copies ``status``, ``sunset_at`` and ``last_seen_at``. Only
    the main event has a finding, because the sweep judges main events only.
    """
    project, event_type, _config = _seed_project(session)
    facts: dict[str, Any] = {
        "status": EventStatus.deprecated,
        "sunset_at": _NOW - timedelta(days=60),
        "last_seen_at": _NOW - timedelta(days=1),
    }
    source = _add_event(session, project, event_type, "old_purchase", **facts)
    session.add(open_sunset_finding(source, at=_NOW))
    branch = _open_working_branch(session, project)
    _add_event(session, project, event_type, "old_purchase", branch_id=branch.id, **facts)
    return project


def _open_working_branch(session: Session, project: Project) -> PlanBranch:
    branch = PlanBranch(
        id=uuid.uuid4(),
        project_id=project.id,
        name="q4-cleanup",
        kind=BranchKind.working.value,
        status=BranchStatus.draft.value,
        description="",
    )
    session.add(branch)
    session.commit()
    return branch


def test_an_open_working_branch_does_not_duplicate_the_overdue_count(
    sync_session: Session,
) -> None:
    project = _overdue_event_copied_to_a_branch(sync_session)

    assert _sunset_digest_count(sync_session, project, _NOW) == 1


def test_a_sunset_pulled_forward_inside_a_branch_does_not_count(sync_session: Session) -> None:
    project, event_type, _config = _seed_project(sync_session)
    last_seen_at = _NOW - timedelta(days=1)
    _add_event(
        sync_session,
        project,
        event_type,
        "legacy_signup",
        status=EventStatus.deprecated,
        sunset_at=_NOW + timedelta(days=30),
        last_seen_at=last_seen_at,
    )
    branch = _open_working_branch(sync_session, project)
    _add_event(
        sync_session,
        project,
        event_type,
        "legacy_signup",
        status=EventStatus.deprecated,
        sunset_at=_NOW - timedelta(days=60),
        last_seen_at=last_seen_at,
        branch_id=branch.id,
    )

    assert _sunset_digest_count(sync_session, project, _NOW) == 0


def test_the_weekly_digest_task_delivers_the_main_branch_overdue_count(
    sync_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    with sync_session_factory() as session:
        project = _overdue_event_copied_to_a_branch(session)
        session.add(
            AlertDestination(
                id=uuid.uuid4(),
                project_id=project.id,
                type=AlertDestinationType.slack.value,
                name="Checkout Slack",
                enabled=True,
                webhook_url_encrypted=encrypt_value(
                    "https://hooks.slack.com/services/T00000000/B00000000/abcdefghijklmnop"
                ),
            )
        )
        session.commit()
    # Recorded at the channel, so the egress and enabled guards stay in the path.
    messages: list[str] = []
    monkeypatch.setattr("tripl.outbound.http.reject_private_target", lambda _url, *, field: None)
    monkeypatch.setattr(
        "tripl.outbound.http.post_json", lambda _url, body: messages.append(slack_post(body)[0])
    )

    result = send_weekly_plan_digest.run()

    assert result == {"destinations_checked": 1, "sent": 1, "failed": 0}
    assert len(messages) == 1
    assert _digest_count(messages[0], "Deprecated events still receiving data") == 1


# --------------------------------------------------------------------------- #
# Dead implemented events
# --------------------------------------------------------------------------- #


def test_dead_event_clause_gives_only_never_seen_events_a_grace(sync_session: Session) -> None:
    project, event_type, _config = _seed_project(sync_session)
    cutoff = _NOW - timedelta(days=DEAD_EVENT_DAYS)
    old_row = _NOW - timedelta(days=DEAD_EVENT_DAYS + 10)
    young_row = _NOW - timedelta(days=1)
    cases = {
        # Authored long ago and never arrived: dead.
        "never_seen_old": (EventStatus.implemented, None, old_row),
        # Authored yesterday: not dead yet, it may simply not have shipped.
        "never_seen_new": (EventStatus.implemented, None, young_row),
        # Seen, then quiet past the cutoff: dead however young its plan row is.
        "quiet_live": (EventStatus.live, _NOW - timedelta(days=DEAD_EVENT_DAYS + 1), young_row),
        "recent_live": (EventStatus.live, _NOW - timedelta(days=1), old_row),
        # Not something the plan says should be sending.
        "old_draft": (EventStatus.draft, None, old_row),
        "old_deprecated": (EventStatus.deprecated, None, old_row),
    }
    for name, (status, seen, created) in cases.items():
        _add_event(
            sync_session,
            project,
            event_type,
            name,
            status=status,
            last_seen_at=seen,
            created_at=created,
        )

    dead = set(
        sync_session.execute(
            select(Event.name).where(Event.project_id == project.id, dead_event_clause(cutoff))
        ).scalars()
    )

    assert dead == {"never_seen_old", "quiet_live"}
    digest = _build_plan_digest_message(sync_session, project=project, now=_NOW)
    assert _digest_count(digest, "Missing events (implemented or live, no data)") == len(dead)


def test_the_health_scores_stale_window_is_the_dead_event_window() -> None:
    """``health_weights`` documents its stale window as this one; keep them equal."""
    assert health_weights.SEEN_STALE_DAYS == DEAD_EVENT_DAYS
