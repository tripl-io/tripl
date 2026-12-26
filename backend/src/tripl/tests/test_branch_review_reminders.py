"""Reminders for plan-branch reviews that have waited too long.

Driven through ``produce_notifications(session, "review_reminders", now)`` on a
file-backed SQLite database, with branches, reviewers and the original
``branch_review_requested`` notifications seeded directly.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from tripl.jobs.schedules import CronSchedule
from tripl.models.notification import Notification
from tripl.models.organization import DEFAULT_ORG_ID, OrganizationMember
from tripl.models.plan_branch import BranchKind, PlanBranch
from tripl.models.plan_branch_approval import PlanBranchApproval
from tripl.models.plan_branch_reviewer import PlanBranchReviewer
from tripl.models.project import Project
from tripl.models.project_member import ProjectMember
from tripl.models.subscription import Subscription
from tripl.models.user import User
from tripl.services.notifications import notification_service
from tripl.services.plan import branch_review_queue
from tripl.worker.app import load_worker_registry
from tripl.worker.tasks import notification_producers

NOW = datetime(2026, 9, 27, 9, tzinfo=UTC)
AFTER = branch_review_queue.REVIEW_REMINDER_AFTER


class World:
    """One project, an author, a reviewer, and one branch asked of that reviewer."""

    def __init__(self, session: Session, *, status: str = "ready_for_review", demo: bool = False):
        self.session = session
        self.project = Project(id=uuid.uuid4(), name="Shop", slug="shop", is_demo=demo)
        session.add(self.project)
        session.flush()
        self.author = self.member("author@example.com")
        self.reviewer = self.member("reviewer@example.com")
        self.branch = PlanBranch(
            id=uuid.uuid4(),
            project_id=self.project.id,
            name="checkout",
            kind=BranchKind.working.value,
            status=status,
            created_by=self.author,
        )
        session.add(self.branch)
        session.flush()
        self.added = NOW - AFTER - timedelta(hours=1)
        session.add(
            PlanBranchReviewer(
                branch_id=self.branch.id, user_id=self.reviewer, created_at=self.added
            )
        )
        session.commit()

    def member(self, email: str) -> uuid.UUID:
        user = User(id=uuid.uuid4(), email=email, name=email.split("@")[0], password_hash="x")
        self.session.add(user)
        self.session.flush()
        self.session.add(
            OrganizationMember(organization_id=DEFAULT_ORG_ID, user_id=user.id, role="member")
        )
        self.session.add(ProjectMember(project_id=self.project.id, user_id=user.id, role="editor"))
        self.session.flush()
        return user.id

    def request(self, at: datetime, *, url: str = "/o/default/p/shop/branches/x") -> None:
        self.session.add(
            Notification(
                user_id=self.reviewer,
                project_id=self.project.id,
                kind="branch_review_requested",
                entity_type="branch",
                entity_id=self.branch.id,
                title="asked",
                url=url,
                created_at=at,
            )
        )
        self.session.commit()


def _remind(session: Session, now: datetime = NOW) -> int:
    return notification_producers.produce_notifications(session, "review_reminders", now)


def _reminders(session: Session) -> list[Notification]:
    return list(
        session.scalars(
            select(Notification)
            .where(Notification.url.like("%review_reminder=1"))
            .order_by(Notification.created_at)
        )
    )


def test_a_due_reviewer_is_reminded_once_per_period(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        world = World(session)
        world.request(world.added)

        assert _remind(session) == 1
        (note,) = _reminders(session)
        assert note.user_id == world.reviewer
        assert note.kind == "branch_review_requested"
        assert note.entity_id == world.branch.id
        assert note.emailed_at is None
        assert note.url == f"/o/default/p/shop/branches/{world.branch.id}?review_reminder=1"
        assert "checkout" in note.title
        assert "3 days" in note.title

        # A second run inside the period (an overlapping or repeated beat) sends nothing.
        assert _remind(session, NOW + timedelta(hours=6)) == 0
        assert _remind(session, NOW + AFTER - timedelta(minutes=1)) == 0
        assert len(_reminders(session)) == 1

        # After the period it reminds again, and still counts from the real request.
        assert _remind(session, NOW + AFTER + timedelta(minutes=1)) == 1
        assert len(_reminders(session)) == 2


def test_a_reviewer_added_without_any_notification_is_still_reminded(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The notification may have been muted or failed: fall back to when they were added."""
    with sync_session_factory() as session:
        world = World(session)
        assert _remind(session) == 1
        assert [note.user_id for note in _reminders(session)] == [world.reviewer]


def test_nothing_before_the_threshold_and_a_resubmit_restarts_the_clock(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        world = World(session)
        world.request(NOW - timedelta(days=1))
        assert _remind(session) == 0
        assert _reminders(session) == []
        # ...even though the reviewer row itself is old: the re-submit is the request.
        due = NOW - timedelta(days=1) + AFTER
        assert _remind(session, due - timedelta(hours=1)) == 0
        assert _remind(session, due + timedelta(minutes=1)) == 1


def test_a_reminder_row_does_not_restart_the_clock(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The next reminder is due one period after the last, not one period after a reminder
    moved the request forward."""
    with sync_session_factory() as session:
        world = World(session)
        world.request(world.added)
        _remind(session)
        assert branch_review_queue.due_reviews(session, NOW + AFTER)[0][1] == world.added


@pytest.mark.parametrize("status", ["draft", "changes_requested", "merged", "closed"])
def test_no_reminder_for_a_branch_that_is_not_in_review(
    sync_session_factory: sessionmaker[Session], status: str
) -> None:
    with sync_session_factory() as session:
        World(session, status=status)
        assert _remind(session) == 0


def test_no_reminder_for_a_demo_project(sync_session_factory: sessionmaker[Session]) -> None:
    with sync_session_factory() as session:
        World(session, demo=True)
        assert _remind(session) == 0


def test_no_reminder_once_approved_by_the_reviewer(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        world = World(session)
        session.add(PlanBranchApproval(branch_id=world.branch.id, user_id=world.reviewer))
        session.commit()
        assert _remind(session) == 0


def test_the_author_is_never_reminded_of_their_own_branch(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        world = World(session)
        session.execute(delete(PlanBranchReviewer))
        session.add(
            PlanBranchReviewer(
                branch_id=world.branch.id, user_id=world.author, created_at=world.added
            )
        )
        session.commit()
        assert _remind(session) == 0


def test_no_reminder_for_a_removed_reviewer(sync_session_factory: sessionmaker[Session]) -> None:
    with sync_session_factory() as session:
        World(session)
        session.execute(delete(PlanBranchReviewer))
        session.commit()
        assert _remind(session) == 0


def test_no_reminder_for_a_reviewer_who_left_the_project(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        world = World(session)
        session.execute(delete(ProjectMember).where(ProjectMember.user_id == world.reviewer))
        session.commit()
        assert _remind(session) == 0


def test_no_reminder_for_a_muted_branch(sync_session_factory: sessionmaker[Session]) -> None:
    with sync_session_factory() as session:
        world = World(session)
        session.add(
            Subscription(
                user_id=world.reviewer,
                project_id=world.project.id,
                entity_type="branch",
                entity_id=world.branch.id,
                reasons=["reviewer"],
                muted=True,
            )
        )
        session.commit()
        assert _remind(session) == 0


def test_one_draft_covers_every_due_reviewer_of_a_branch(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        world = World(session)
        second = world.member("second@example.com")
        session.add(
            PlanBranchReviewer(branch_id=world.branch.id, user_id=second, created_at=world.added)
        )
        session.commit()
        assert _remind(session) == 2
        assert {note.user_id for note in _reminders(session)} == {world.reviewer, second}


def test_a_failure_never_escapes(
    sync_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: object) -> None:
        raise RuntimeError("db down")

    monkeypatch.setattr(branch_review_queue, "due_reviews", boom)
    with sync_session_factory() as session:
        World(session)
        assert _remind(session) == 0
        assert session.scalar(select(Notification.id)) is None


def test_the_task_is_registered_and_scheduled_before_the_daily_digest() -> None:
    name = "tripl.worker.tasks.review_reminders.send_review_reminders"
    tasks, schedules = load_worker_registry()
    assert name in tasks
    entry = schedules["send-branch-review-reminders"]
    assert entry.task.name == name
    assert isinstance(entry.schedule, CronSchedule)
    digest = schedules["send-notification-digest-daily"].schedule
    assert isinstance(digest, CronSchedule)
    assert (min(entry.schedule.hour), min(entry.schedule.minute)) < (
        min(digest.hour),
        min(digest.minute),
    )


def test_a_reviewer_with_a_stale_approval_is_not_reminded(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Documented limit: any approval row takes the reviewer out, fresh or not."""
    with sync_session_factory() as session:
        world = World(session)
        session.add(
            PlanBranchApproval(branch_id=world.branch.id, user_id=world.reviewer, plan_hash="old")
        )
        session.commit()
        assert branch_review_queue.due_reviews(session, NOW) == []


def test_each_reminder_states_that_reviewers_own_wait(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        world = World(session)
        later = world.member("later@example.com")
        world.request(NOW - timedelta(days=10))
        session.execute(
            update(PlanBranchReviewer)
            .where(PlanBranchReviewer.user_id == world.reviewer)
            .values(created_at=NOW - timedelta(days=11))
        )
        session.add(
            PlanBranchReviewer(
                branch_id=world.branch.id, user_id=later, created_at=NOW - timedelta(days=4)
            )
        )
        session.commit()
        assert _remind(session) == 2
        titles = {note.user_id: note.title for note in _reminders(session)}
        assert "10 days" in titles[world.reviewer]
        assert "4 days" in titles[later]


def test_a_reviewer_who_only_holds_a_viewer_seat_is_not_reminded(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        world = World(session)
        session.execute(
            update(ProjectMember)
            .where(ProjectMember.user_id == world.reviewer)
            .values(role="viewer")
        )
        session.commit()
        assert _remind(session) == 0


def test_a_muted_reviewer_gets_the_branch_wide_request_not_their_old_added_date(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The submit notified someone else only; the muted reviewer's wait starts there."""
    with sync_session_factory() as session:
        world = World(session)
        other = world.member("other@example.com")
        submitted = NOW - timedelta(hours=2)
        session.add(
            Notification(
                user_id=other,
                project_id=world.project.id,
                kind="branch_review_requested",
                entity_type="branch",
                entity_id=world.branch.id,
                title="asked",
                url="/o/default/p/shop/branches/x",
                created_at=submitted,
            )
        )
        session.commit()
        assert branch_review_queue.due_reviews(session, NOW) == []


def test_one_failing_draft_does_not_cost_the_others(
    sync_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    with sync_session_factory() as session:
        world = World(session)
        real = notification_service.notify_sync
        calls: list[str] = []

        def flaky(*args: Any, **kwargs: Any) -> Any:
            calls.append(str(kwargs["title"]))
            if len(calls) == 1:
                raise RuntimeError("bad row")
            return real(*args, **kwargs)

        later = world.member("later@example.com")
        session.add(
            PlanBranchReviewer(
                branch_id=world.branch.id, user_id=later, created_at=NOW - timedelta(days=5)
            )
        )
        session.commit()
        monkeypatch.setattr(notification_service, "notify_sync", flaky)
        assert _remind(session) == 1
        assert len(calls) == 2
