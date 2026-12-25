"""When the scheduler dispatches a collection: active and stale jobs, cooldowns and backoff."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from _pytest.monkeypatch import MonkeyPatch
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.intervals import get_interval
from tripl.models.event_metric import EventMetric
from tripl.models.project import Project
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.tests._metrics_world import _create_scan_config, _current_hour_boundary
from tripl.tests._metrics_world import source_never_late as source_never_late
from tripl.worker.tasks.metrics import schedule as metrics_schedule
from tripl.worker.tasks.metrics import tasks as metrics
from tripl.worker.tasks.metrics._helpers import STALE_ACTIVE_SCAN_JOB_TIMEOUT


def test_check_metrics_due_skips_dispatch_when_active_job_exists(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        job = ScanJob(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            status=ScanJobStatus.pending.value,
        )
        session.add(job)
        session.commit()
        config_id = config.id
        job_id = job.id

    dispatched: list[tuple[str, str]] = []

    def fake_delay(scan_config_id: str, scan_job_id: str) -> None:
        dispatched.append((scan_config_id, scan_job_id))

    monkeypatch.setattr(
        metrics_schedule.collect_metrics,
        "delay",
        fake_delay,
    )

    result = metrics_schedule.check_metrics_due.run()

    assert result == {"checked": 1, "dispatched": 0}
    assert dispatched == []

    with sync_session_factory() as session:
        jobs = (
            session.execute(select(ScanJob).where(ScanJob.scan_config_id == config_id))
            .scalars()
            .all()
        )
    assert len(jobs) == 1
    assert jobs[0].id == job_id
    assert jobs[0].status == ScanJobStatus.pending.value


def _prepare_demo_dispatch(
    session: Session, *, recent_scheduled_job: bool, manual_job: bool
) -> uuid.UUID:
    """A demo scan config that is due, with an optional recent job history."""
    config = _create_scan_config(session)
    project = session.get(Project, config.project_id)
    assert project is not None
    project.is_demo = True
    now = datetime.now(UTC)
    # An ACTIVE demo. The dispatcher skips a PAUSED one outright,
    # and these tests are about the cooldown, so the pause gate must not be what
    # holds them back. A demo with both stamps NULL reads as paused, which would
    # leave `test_demo_collection_is_deferred_by_the_cooldown` passing for the
    # wrong reason.
    project.demo_seeded_at = now - timedelta(days=3)
    project.demo_last_accessed_at = now
    if recent_scheduled_job:
        session.add(
            ScanJob(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                status=ScanJobStatus.completed.value,
                created_at=now - timedelta(hours=1),
                completed_at=now - timedelta(hours=1),
                # What the dispatcher writes: the positive ``mode`` stamp is what
                # marks a job as a scheduled collection.
                result_summary={"mode": metrics.METRICS_COLLECTION_MODE},
            )
        )
    if manual_job:
        # A visitor's "Run scan" minutes ago: a job with no dispatcher ``mode``.
        session.add(
            ScanJob(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                status=ScanJobStatus.completed.value,
                created_at=now - timedelta(minutes=5),
                completed_at=now - timedelta(minutes=5),
                result_summary={"events_created": 0},
            )
        )
    session.commit()
    return config.id


def test_demo_collection_is_deferred_by_the_cooldown(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """A demo that collected an hour ago must not collect again."""
    with sync_session_factory() as session:
        _prepare_demo_dispatch(session, recent_scheduled_job=True, manual_job=False)

    dispatched: list[tuple[str, str]] = []
    monkeypatch.setattr(
        metrics_schedule.collect_metrics,
        "delay",
        lambda scan_config_id, scan_job_id: dispatched.append((scan_config_id, scan_job_id)),
    )

    result = metrics_schedule.check_metrics_due.run()

    assert result["dispatched"] == 0
    assert dispatched == []


def test_demo_cooldown_ignores_jobs_the_dispatcher_did_not_write(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """Only a scheduled collection starts the cooldown; a manual scan does not.

    The cooldown reads the dispatcher's ``mode`` stamp, so a visitor running
    "Run scan" on a demo minutes ago neither defers nor counts as the scheduled
    collection that advances the demo.
    """
    with sync_session_factory() as session:
        _prepare_demo_dispatch(session, recent_scheduled_job=False, manual_job=True)

    dispatched: list[tuple[str, str]] = []
    monkeypatch.setattr(
        metrics_schedule.collect_metrics,
        "delay",
        lambda scan_config_id, scan_job_id: dispatched.append((scan_config_id, scan_job_id)),
    )

    result = metrics_schedule.check_metrics_due.run()

    assert result["dispatched"] == 1
    assert len(dispatched) == 1


def test_non_demo_projects_are_not_subject_to_the_cooldown(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """The cooldown is demo-only — a real project keeps its configured cadence."""
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        now = datetime.now(UTC)
        session.add(
            ScanJob(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                status=ScanJobStatus.completed.value,
                created_at=now - timedelta(minutes=10),
                completed_at=now - timedelta(minutes=10),
                result_summary={"events_created": 0},
            )
        )
        session.commit()

    dispatched: list[tuple[str, str]] = []
    monkeypatch.setattr(
        metrics_schedule.collect_metrics,
        "delay",
        lambda scan_config_id, scan_job_id: dispatched.append((scan_config_id, scan_job_id)),
    )

    result = metrics_schedule.check_metrics_due.run()

    assert result["dispatched"] == 1


def test_check_metrics_due_creates_pending_job_before_dispatch(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        config_id = config.id

    dispatched: list[tuple[str, str]] = []

    def fake_delay(scan_config_id: str, scan_job_id: str) -> None:
        dispatched.append((scan_config_id, scan_job_id))

    monkeypatch.setattr(
        metrics_schedule.collect_metrics,
        "delay",
        fake_delay,
    )

    result = metrics_schedule.check_metrics_due.run()

    assert result == {"checked": 1, "dispatched": 1}
    assert dispatched[0][0] == str(config_id)

    with sync_session_factory() as session:
        jobs = (
            session.execute(select(ScanJob).where(ScanJob.scan_config_id == config_id))
            .scalars()
            .all()
        )

    assert len(jobs) == 1
    assert str(jobs[0].id) == dispatched[0][1]
    assert jobs[0].status == ScanJobStatus.pending.value
    assert jobs[0].started_at is None


def test_check_metrics_due_reaps_stale_active_job_and_dispatches_replacement(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    stale_at = datetime.now(UTC) - STALE_ACTIVE_SCAN_JOB_TIMEOUT - timedelta(minutes=5)
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        stale_job = ScanJob(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            status=ScanJobStatus.running.value,
            created_at=stale_at,
            started_at=stale_at,
            updated_at=stale_at,
        )
        session.add(stale_job)
        session.commit()
        config_id = config.id
        stale_job_id = stale_job.id

    dispatched: list[tuple[str, str]] = []

    def fake_delay(scan_config_id: str, scan_job_id: str) -> None:
        dispatched.append((scan_config_id, scan_job_id))

    monkeypatch.setattr(metrics_schedule.collect_metrics, "delay", fake_delay)

    result = metrics_schedule.check_metrics_due.run()

    assert result == {"checked": 1, "dispatched": 1}
    assert dispatched[0][0] == str(config_id)

    with sync_session_factory() as session:
        jobs = (
            session.execute(
                select(ScanJob)
                .where(ScanJob.scan_config_id == config_id)
                .order_by(ScanJob.created_at.asc())
            )
            .scalars()
            .all()
        )

    assert len(jobs) == 2
    assert jobs[0].id == stale_job_id
    assert jobs[0].status == ScanJobStatus.failed.value
    assert jobs[0].completed_at is not None
    assert jobs[0].error_message is not None
    assert "Marked failed by scheduler" in jobs[0].error_message
    assert str(jobs[1].id) == dispatched[0][1]
    assert jobs[1].status == ScanJobStatus.pending.value


def test_check_metrics_due_uses_updated_at_as_running_job_activity(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        running_job = ScanJob(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            status=ScanJobStatus.running.value,
            created_at=now - STALE_ACTIVE_SCAN_JOB_TIMEOUT - timedelta(minutes=10),
            started_at=now - STALE_ACTIVE_SCAN_JOB_TIMEOUT - timedelta(minutes=10),
            updated_at=now - timedelta(minutes=1),
        )
        session.add(running_job)
        session.commit()
        job_id = running_job.id

    dispatched: list[tuple[str, str]] = []
    monkeypatch.setattr(
        metrics_schedule.collect_metrics,
        "delay",
        lambda scan_config_id, scan_job_id: dispatched.append((scan_config_id, scan_job_id)),
    )

    result = metrics_schedule.check_metrics_due.run()

    assert result == {"checked": 1, "dispatched": 0}
    assert dispatched == []

    with sync_session_factory() as session:
        reloaded = session.get(ScanJob, job_id)

    assert reloaded is not None
    assert reloaded.status == ScanJobStatus.running.value
    assert reloaded.completed_at is None
    assert reloaded.error_message is None


def test_check_metrics_due_reaps_shadowed_stale_running_job(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """A stale RUNNING job is reaped even when a fresher, non-stale PENDING job
    exists for the same config.

    Regression: the dispatcher used to inspect only the *newest* active job, so
    a stuck old running job could be permanently shadowed by a fresher pending
    row and never reaped — it stayed `running` forever.
    """
    now = datetime.now(UTC)
    stale_at = now - STALE_ACTIVE_SCAN_JOB_TIMEOUT - timedelta(minutes=10)
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        stale_running = ScanJob(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            status=ScanJobStatus.running.value,
            created_at=stale_at,
            started_at=stale_at,
            updated_at=stale_at,
        )
        fresh_pending = ScanJob(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            status=ScanJobStatus.pending.value,
        )
        session.add_all([stale_running, fresh_pending])
        session.commit()
        config_id = config.id
        stale_id = stale_running.id
        fresh_id = fresh_pending.id

    dispatched: list[tuple[str, str]] = []
    monkeypatch.setattr(
        metrics_schedule.collect_metrics,
        "delay",
        lambda scan_config_id, scan_job_id: dispatched.append((scan_config_id, scan_job_id)),
    )

    result = metrics_schedule.check_metrics_due.run()

    # The fresh pending job is still live, so no replacement is dispatched...
    assert result == {"checked": 1, "dispatched": 0}
    assert dispatched == []

    with sync_session_factory() as session:
        jobs = {
            job.id: job
            for job in session.execute(
                select(ScanJob).where(ScanJob.scan_config_id == config_id)
            ).scalars()
        }

    # ...but the shadowed stale running job is reaped instead of left stuck.
    assert jobs[stale_id].status == ScanJobStatus.failed.value
    assert jobs[stale_id].completed_at is not None
    assert jobs[fresh_id].status == ScanJobStatus.pending.value


def _seed_job_history(
    session: Session,
    scan_config_id: uuid.UUID,
    *,
    statuses: list[str],
    newest_age: timedelta,
    mode: str | None = metrics.METRICS_COLLECTION_MODE,
) -> None:
    """Write one terminal ScanJob per status, newest first, spaced an hour apart.

    ``mode`` defaults to what the dispatcher stamps on its own jobs, because the
    failure streak only counts those. Pass ``None`` to simulate the rows another
    producer writes against the same scan_config_id — a manual scan, a replay, an
    event-group apply — which must neither feed the streak nor clear it.
    """
    now = datetime.now(UTC)
    for offset, status in enumerate(statuses):
        stamped = now - newest_age - timedelta(hours=offset)
        session.add(
            ScanJob(
                id=uuid.uuid4(),
                scan_config_id=scan_config_id,
                status=status,
                created_at=stamped,
                completed_at=stamped,
                result_summary=None if mode is None else {"mode": mode},
            )
        )
    session.commit()


def _run_dispatcher(monkeypatch: MonkeyPatch) -> tuple[dict[str, int], list[tuple[str, str]]]:
    """Run check_metrics_due against the test DB, capturing what it dispatched."""
    dispatched: list[tuple[str, str]] = []
    monkeypatch.setattr(
        metrics_schedule.collect_metrics,
        "delay",
        lambda scan_config_id, scan_job_id: dispatched.append((scan_config_id, scan_job_id)),
    )
    return metrics_schedule.check_metrics_due.run(), dispatched


def test_check_metrics_due_backs_off_after_consecutive_failures(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """A config that keeps failing waits instead of retrying on every beat tick.

    "Due" is derived from max(EventMetric.bucket), which a collection that dies
    before writing a row never advances — so before the failure backoff this config was
    re-dispatched every 300 s forever (prod: 200 failed jobs in 17 h, each a ~30 s
    warehouse query).
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        config_id = config.id
        _seed_job_history(
            session,
            config_id,
            statuses=[ScanJobStatus.failed.value] * metrics_schedule.FAILURE_BACKOFF_AFTER,
            # Well inside the one-interval (1h) wait the third failure earns.
            newest_age=timedelta(minutes=10),
        )

    result, dispatched = _run_dispatcher(monkeypatch)

    assert result == {"checked": 1, "dispatched": 0}
    assert dispatched == []

    # No junk pending row either — the whole point is to stop filling scan_jobs.
    with sync_session_factory() as session:
        jobs = (
            session.execute(select(ScanJob).where(ScanJob.scan_config_id == config_id))
            .scalars()
            .all()
        )
    assert len(jobs) == metrics_schedule.FAILURE_BACKOFF_AFTER
    assert {job.status for job in jobs} == {ScanJobStatus.failed.value}


def test_failure_streak_ignores_jobs_this_dispatcher_did_not_create(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """Manual scans share scan_jobs with collection and must not move the streak.

    ``scan_jobs`` is keyed on scan_config_id and written by run_scan, metrics
    replay and event-group apply as well as by this dispatcher.
    Counting them by exclusion broke both ways: a user's failed "Run now" would
    trigger a backoff on collection, and one successful "Run now" would clear a
    real streak and let the 5-minute storm resume.
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        config_id = config.id
        # Enough foreign failures to trip the threshold if they were counted.
        _seed_job_history(
            session,
            config_id,
            statuses=[ScanJobStatus.failed.value] * (metrics_schedule.FAILURE_BACKOFF_AFTER + 2),
            newest_age=timedelta(minutes=5),
            mode=None,
        )

    result, dispatched = _run_dispatcher(monkeypatch)
    assert result == {"checked": 1, "dispatched": 1}, "foreign failures must not defer collection"
    assert len(dispatched) == 1

    # And the mirror case: a foreign SUCCESS on top of a real streak must not
    # look like a recovery.
    with sync_session_factory() as session:
        session.execute(delete(ScanJob).where(ScanJob.scan_config_id == config_id))
        session.commit()
        _seed_job_history(
            session,
            config_id,
            statuses=[ScanJobStatus.failed.value] * metrics_schedule.FAILURE_BACKOFF_AFTER,
            newest_age=timedelta(minutes=10),
        )
        _seed_job_history(
            session,
            config_id,
            statuses=[ScanJobStatus.completed.value],
            newest_age=timedelta(minutes=1),
            mode=None,
        )

    result, dispatched = _run_dispatcher(monkeypatch)
    assert result == {"checked": 1, "dispatched": 0}, "a foreign success must not clear the streak"
    assert dispatched == []


def test_check_metrics_due_retries_once_the_backoff_window_has_elapsed(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """Backoff defers the retry; it never abandons the config."""
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        _seed_job_history(
            session,
            config.id,
            statuses=[ScanJobStatus.failed.value] * metrics_schedule.FAILURE_BACKOFF_AFTER,
            # Past the 1h (one interval) wait for the first backed-off attempt.
            newest_age=timedelta(minutes=90),
        )

    result, dispatched = _run_dispatcher(monkeypatch)

    assert result == {"checked": 1, "dispatched": 1}
    assert len(dispatched) == 1


def test_check_metrics_due_does_not_back_off_below_the_failure_threshold(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """A short run of failures still retries immediately.

    This is what keeps the stale-job reaper above honest: it marks a hung job
    failed moments before the streak is measured, and that single fresh failure
    must not defer the replacement dispatch it exists to trigger.
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        _seed_job_history(
            session,
            config.id,
            statuses=[ScanJobStatus.failed.value] * (metrics_schedule.FAILURE_BACKOFF_AFTER - 1),
            newest_age=timedelta(minutes=1),
        )

    result, dispatched = _run_dispatcher(monkeypatch)

    assert result == {"checked": 1, "dispatched": 1}
    assert len(dispatched) == 1


def test_check_metrics_due_dispatches_healthy_config_despite_older_failures(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """A healthy config keeps its cadence — the streak breaks at the first success.

    A config that failed for a while and then recovered must dispatch the instant
    its bucket check says due, with no residual penalty from the old failures.
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        _seed_job_history(
            session,
            config.id,
            statuses=[
                ScanJobStatus.completed.value,
                *[ScanJobStatus.failed.value] * (metrics_schedule.FAILURE_BACKOFF_AFTER + 2),
            ],
            newest_age=timedelta(minutes=1),
        )

    result, dispatched = _run_dispatcher(monkeypatch)

    assert result == {"checked": 1, "dispatched": 1}
    assert len(dispatched) == 1


def test_failure_backoff_delay_grows_then_holds_at_a_bounded_ceiling() -> None:
    """The delay doubles per failure and is clamped by both ceilings."""
    hour = timedelta(hours=1)

    # Below the threshold there is no wait at all — nothing changes for a config
    # that merely blipped.
    for streak in range(metrics_schedule.FAILURE_BACKOFF_AFTER):
        assert metrics_schedule._failure_backoff_delay(streak, hour) is None

    # 1x, 2x, 4x, 8x the interval, then held at FAILURE_BACKOFF_MAX_INTERVALS.
    assert metrics_schedule._failure_backoff_delay(3, hour) == hour
    assert metrics_schedule._failure_backoff_delay(4, hour) == 2 * hour
    assert metrics_schedule._failure_backoff_delay(5, hour) == 4 * hour
    assert metrics_schedule._failure_backoff_delay(6, hour) == 8 * hour
    assert metrics_schedule._failure_backoff_delay(9, hour) == 8 * hour

    # A short interval hits the 8x multiple long before the absolute ceiling...
    quarter = timedelta(minutes=15)
    assert metrics_schedule._failure_backoff_delay(20, quarter) == 2 * hour

    # ...while a coarse one is held at its own interval rather than being pushed
    # out to 8 weeks, so a fixed weekly config is not left looking dead.
    week = timedelta(weeks=1)
    assert metrics_schedule._failure_backoff_delay(20, week) == week


@pytest.mark.parametrize("interval", ["15m", "1h", "6h", "1d", "1w"])
def test_failure_backoff_delay_holds_for_a_long_streak(interval: str) -> None:
    """A long failure streak stays at the ceiling instead of overflowing.

    ``_consecutive_failure_streak`` counts up to 40 failed collections. The
    delay used to be ``interval * 2 ** (streak - 3)`` before the clamp, and a
    timedelta that large raises ``OverflowError`` (from streak 31 for 1w, 40
    for 15m), which aborted ``check_metrics_due`` for every config each tick.
    """
    delta = get_interval(interval).delta
    ceiling = metrics_schedule._failure_backoff_delay(20, delta)
    for streak in range(20, 200):
        assert metrics_schedule._failure_backoff_delay(streak, delta) == ceiling


def _seed_completed_collection(
    session: Session,
    scan_config_id: uuid.UUID,
    *,
    window_to: datetime,
    completed_ago: timedelta = timedelta(minutes=1),
    mode: str = metrics.METRICS_COLLECTION_MODE,
) -> None:
    """Write the ScanJob a FINISHED collection leaves behind, and nothing else.

    No EventMetric row is written on purpose: that is the case this fixture
    exists for — a collection that completed against an empty warehouse window
    (or a stream that has gone silent) and therefore advanced no bucket.
    """
    stamped = datetime.now(UTC) - completed_ago
    session.add(
        ScanJob(
            id=uuid.uuid4(),
            scan_config_id=scan_config_id,
            status=ScanJobStatus.completed.value,
            created_at=stamped,
            completed_at=stamped,
            result_summary={
                "mode": mode,
                "time_from": (window_to - timedelta(hours=30)).isoformat(),
                "time_to": window_to.isoformat(),
                "event_metrics": 0,
                "type_metrics": 0,
            },
        )
    )
    session.commit()


def test_completed_collection_that_wrote_no_rows_is_not_redispatched_next_tick(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """A successful but EMPTY collection still costs an interval of quiet.

    Due-ness used to read ``max(EventMetric.bucket)`` alone, so a fresh config
    whose warehouse window holds no data yet completed, wrote nothing, left that
    watermark at NULL and was re-dispatched on the very next 300 s tick — forever,
    without ever registering the failure the scan-config backoff keys on.
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        config_id = config.id
        _seed_completed_collection(session, config_id, window_to=_current_hour_boundary())

    result, dispatched = _run_dispatcher(monkeypatch)

    assert result == {"checked": 1, "dispatched": 0}
    assert dispatched == []
    # And no junk pending row: the point is to stop filling scan_jobs, not to
    # create a row and then not run it.
    with sync_session_factory() as session:
        pending = (
            session.execute(
                select(ScanJob).where(
                    ScanJob.scan_config_id == config_id,
                    ScanJob.status == ScanJobStatus.pending.value,
                )
            )
            .scalars()
            .all()
        )
    assert pending == []


def test_silent_stream_is_not_recollected_before_its_next_bucket(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """The same guard for a config that HAS collected and then went quiet.

    Its newest stored bucket is hours behind the latest complete one, so the
    bucket check alone says "due" on every tick even though the collection that
    just ran already covered that grid and found nothing.
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        boundary = _current_hour_boundary()
        session.add(
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                event_type_id=config.event_type_id,
                bucket=boundary - timedelta(hours=5),
                count=12,
            )
        )
        session.commit()
        _seed_completed_collection(session, config.id, window_to=boundary)

    result, dispatched = _run_dispatcher(monkeypatch)

    assert result == {"checked": 1, "dispatched": 0}
    assert dispatched == []


def test_empty_collection_is_retried_once_its_own_interval_has_passed(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """The watermark defers the retry by one interval; it never abandons the config."""
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        _seed_completed_collection(
            session,
            config.id,
            # Collected up to the PREVIOUS boundary: a new complete bucket exists.
            window_to=_current_hour_boundary() - timedelta(hours=1),
            completed_ago=timedelta(minutes=61),
        )

    result, dispatched = _run_dispatcher(monkeypatch)

    assert result == {"checked": 1, "dispatched": 1}
    assert len(dispatched) == 1


def test_replay_window_is_not_read_as_scheduled_collection_progress(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """Only a metrics_collection job carries the live grid's watermark.

    A replay's window is an explicit historical range the user picked, so its end
    says nothing about how far the live grid has been collected. Reading it as
    progress would silence scheduled collection for a whole interval on a config
    that has never run one. (The other producers of completed jobs on this
    scan_config_id — a catalog scan, an event-group apply — carry no ``mode``
    stamp at all and are excluded by the same predicate.)
    """
    boundary = _current_hour_boundary()
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        _seed_completed_collection(
            session, config.id, window_to=boundary, mode=metrics.METRICS_REPLAY_MODE
        )

    result, dispatched = _run_dispatcher(monkeypatch)

    assert result == {"checked": 1, "dispatched": 1}
    assert len(dispatched) == 1
