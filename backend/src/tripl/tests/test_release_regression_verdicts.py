"""The release-regression verdicts a scan writes for each app version."""

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.event import Event
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.release_regression import ReleaseComparability, ReleaseRegression
from tripl.models.scan_config import ScanConfig
from tripl.tests._metrics_world import _create_scan_config
from tripl.tests._metrics_world import source_never_late as source_never_late
from tripl.worker.tasks.metrics import tasks as metrics


def _seed_app_version_breakdowns(
    session: Session,
    config: ScanConfig,
    *,
    login_id: uuid.UUID,
    filler_id: uuid.UUID,
) -> None:
    """Mature 2.0.0 across 10 daily buckets; 2.1.0 ships on day 7 (active) but
    Login disappears (no 2.1.0 rows for it)."""
    days = [datetime(2026, 1, d) for d in range(1, 11)]
    for day in days:
        for event_id, count in ((login_id, 100), (filler_id, 900)):
            session.add(
                EventMetricBreakdown(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    event_id=event_id,
                    event_type_id=None,
                    bucket=day,
                    breakdown_column="app_version",
                    breakdown_value="2.0.0",
                    is_other=False,
                    count=count,
                )
            )
    for day in days[6:]:
        session.add(
            EventMetricBreakdown(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                event_id=filler_id,
                event_type_id=None,
                bucket=day,
                breakdown_column="app_version",
                breakdown_value="2.1.0",
                is_other=False,
                count=500,
            )
        )


def test_recalculate_release_regressions_flags_missing_event_idempotently(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        config.app_version_column = "app_version"
        login = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Login",
            description="",
            status="implemented",
        )
        filler = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Filler",
            description="",
            status="implemented",
        )
        session.add_all([login, filler])
        session.commit()
        login_id = login.id
        _seed_app_version_breakdowns(session, config, login_id=login_id, filler_id=filler.id)
        session.commit()

        detected = metrics._recalculate_release_regressions(session, config)
        session.commit()
        assert detected == 1
        rows = (
            session.execute(
                select(ReleaseRegression).where(ReleaseRegression.scan_config_id == config.id)
            )
            .scalars()
            .all()
        )
        assert len(rows) == 1
        regression = rows[0]
        assert regression.scope_type == "event"
        assert regression.event_id == login_id
        assert regression.version == "2.1.0"
        assert regression.previous_version == "2.0.0"
        assert regression.kind == "missing"
        assert regression.observed_count == 0
        assert regression.expected_count == 200.0

        # Re-run replaces, never accumulates.
        detected_again = metrics._recalculate_release_regressions(session, config)
        session.commit()
        assert detected_again == 1
        rows_again = (
            session.execute(
                select(ReleaseRegression).where(ReleaseRegression.scan_config_id == config.id)
            )
            .scalars()
            .all()
        )
        assert len(rows_again) == 1

        # The pass records that it could judge the release, not only what it
        # found. Zero rows and a comparable verdict is a clean bill of health;
        # zero rows and no verdict at all is not.
        verdicts = {
            v.scope_type: v
            for v in (
                session.execute(
                    select(ReleaseComparability).where(
                        ReleaseComparability.scan_config_id == config.id
                    )
                )
                .scalars()
                .all()
            )
        }
        assert set(verdicts) == {"event", "event_type"}
        assert verdicts["event"].comparable is True
        assert verdicts["event"].reason == "comparable"
        assert verdicts["event"].version == "2.1.0"
        assert verdicts["event"].previous_version == "2.0.0"
        assert verdicts["event"].app_version_column == "app_version"
        # Not a hand-over: the newest release is the one judged, and is named.
        assert verdicts["event"].latest_active_version == "2.1.0"
        assert verdicts["event"].handed_over is False
        assert verdicts["event"].latest_release_share is not None
        # The event-type scope has no breakdown rows of its own, but the release
        # pair and its populations come from the shared event-level totals, so
        # that scope is comparable too — it simply has nothing to report.
        assert verdicts["event_type"].comparable is True
        assert verdicts["event_type"].version == "2.1.0"


def test_recalculate_release_regressions_records_a_withheld_verdict(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A suppressed comparison and a healthy one used to be byte-identical: no
    rows either way, the verdict logged at INFO and dropped. The acme-ios 15.7.4
    mix (two thirds of the rollout's volume in onboarding screens the baseline
    barely visited) has to leave a readable trace instead."""
    days = [datetime(2026, 1, d) for d in range(1, 11)]
    steady = {"main": 700, "onboarding": 20, "purchase": 280}
    fresh = {"main": 60, "onboarding": 640, "purchase": 300}
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        config.app_version_column = "app_version"
        events = {
            name: Event(
                id=uuid.uuid4(),
                project_id=config.project_id,
                event_type_id=config.event_type_id,
                name=f"event_name={name}",
                description="",
                status="implemented",
            )
            for name in steady
        }
        session.add_all(list(events.values()))
        session.commit()

        for day in days:
            for name, count in steady.items():
                session.add(
                    EventMetricBreakdown(
                        id=uuid.uuid4(),
                        scan_config_id=config.id,
                        event_id=events[name].id,
                        event_type_id=None,
                        bucket=day,
                        breakdown_column="app_version",
                        breakdown_value="2.0.0",
                        is_other=False,
                        count=count,
                    )
                )
        for day in days[6:]:
            for name, count in fresh.items():
                session.add(
                    EventMetricBreakdown(
                        id=uuid.uuid4(),
                        scan_config_id=config.id,
                        event_id=events[name].id,
                        event_type_id=None,
                        bucket=day,
                        breakdown_column="app_version",
                        breakdown_value="2.1.0",
                        is_other=False,
                        count=count,
                    )
                )
        session.commit()

        metrics._recalculate_release_regressions(session, config)
        session.commit()

        verdict = (
            session.execute(
                select(ReleaseComparability).where(
                    ReleaseComparability.scan_config_id == config.id,
                    ReleaseComparability.scope_type == "event",
                )
            )
            .scalars()
            .one()
        )
        assert verdict.comparable is False
        assert verdict.reason == "population_mismatch"
        assert verdict.version == "2.1.0"
        assert verdict.previous_version == "2.0.0"
        assert verdict.emerging_share > verdict.max_emerging_share


def test_recalculate_release_regressions_writes_one_verdict_for_both_scopes(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The two persistence passes judge the same release and must not disagree.

    Event-scope sees the acme-ios mix and scores 0.54; the event-type rows here
    are a single type carrying all the traffic, which on its own scores 0.0 and
    comes back comparable. Comparability is a property of the release, so the
    partition that saw the population change decides for both — otherwise the
    type pass persists composition-normalized rows that the event pass had
    already ruled untrustworthy, with nothing downstream filtering by scope.
    """
    days = [datetime(2026, 1, d) for d in range(1, 11)]
    steady = {"main": 700, "onboarding": 20, "purchase": 280}
    fresh = {"main": 60, "onboarding": 640, "purchase": 300}
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        config.app_version_column = "app_version"
        events = {
            name: Event(
                id=uuid.uuid4(),
                project_id=config.project_id,
                event_type_id=config.event_type_id,
                name=f"event_name={name}",
                description="",
                status="implemented",
            )
            for name in steady
        }
        session.add_all(list(events.values()))
        session.commit()

        def _add(*, event_id, event_type_id, bucket, version, count):
            session.add(
                EventMetricBreakdown(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    event_id=event_id,
                    event_type_id=event_type_id,
                    bucket=bucket,
                    breakdown_column="app_version",
                    breakdown_value=version,
                    is_other=False,
                    count=count,
                )
            )

        for day in days:
            for name, count in steady.items():
                _add(
                    event_id=events[name].id,
                    event_type_id=None,
                    bucket=day,
                    version="2.0.0",
                    count=count,
                )
            # The type-scope partition: all of it in one type, so its own
            # composition never moves and it would be judged comparable alone.
            _add(
                event_id=None,
                event_type_id=config.event_type_id,
                bucket=day,
                version="2.0.0",
                count=sum(steady.values()),
            )
        for day in days[6:]:
            for name, count in fresh.items():
                _add(
                    event_id=events[name].id,
                    event_type_id=None,
                    bucket=day,
                    version="2.1.0",
                    count=count,
                )
            _add(
                event_id=None,
                event_type_id=config.event_type_id,
                bucket=day,
                version="2.1.0",
                count=sum(fresh.values()),
            )
        session.commit()

        metrics._recalculate_release_regressions(session, config)
        session.commit()

        verdicts = {
            v.scope_type: v
            for v in (
                session.execute(
                    select(ReleaseComparability).where(
                        ReleaseComparability.scan_config_id == config.id
                    )
                )
                .scalars()
                .all()
            )
        }
        assert set(verdicts) == {"event", "event_type"}
        assert {v.comparable for v in verdicts.values()} == {False}
        assert {v.reason for v in verdicts.values()} == {"population_mismatch"}
        assert {v.version for v in verdicts.values()} == {"2.1.0"}
        # Both rows carry the share that decided the verdict, not the score each
        # partition happened to contribute: a stored 0.0 next to
        # ``comparable=False`` would read as a broken gate.
        assert len({v.emerging_share for v in verdicts.values()}) == 1
        assert all(v.emerging_share > v.max_emerging_share for v in verdicts.values())


def test_recalculate_release_regressions_skips_prerelease_builds(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """``ScanConfig.app_version_prerelease_pattern`` reached the app-version
    chart but not this analyzer, so the two disagreed on the same scan: the chart
    named the shipped release while the regression judged the TestFlight build.
    """
    days = [datetime(2026, 1, d) for d in range(1, 11)]
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        config.app_version_column = "app_version"
        config.app_version_prerelease_pattern = r"\+internal$"
        login = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Login",
            description="",
            status="implemented",
        )
        filler = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="event_name=Filler",
            description="",
            status="implemented",
        )
        session.add_all([login, filler])
        session.commit()

        # Two shipped releases in lockstep, plus an internal build that took real
        # traffic and never sent Login.
        for day in days:
            for version, login_count, filler_count in (
                ("2.0.0", 100, 900),
                ("2.1.0", 100, 900),
                ("2.2.0+internal", 0, 1000),
            ):
                for event, count in ((login, login_count), (filler, filler_count)):
                    session.add(
                        EventMetricBreakdown(
                            id=uuid.uuid4(),
                            scan_config_id=config.id,
                            event_id=event.id,
                            event_type_id=None,
                            bucket=day,
                            breakdown_column="app_version",
                            breakdown_value=version,
                            is_other=False,
                            count=count,
                        )
                    )
        session.commit()

        detected = metrics._recalculate_release_regressions(session, config)
        session.commit()

        assert detected == 0
        verdict = (
            session.execute(
                select(ReleaseComparability).where(
                    ReleaseComparability.scan_config_id == config.id,
                    ReleaseComparability.scope_type == "event",
                )
            )
            .scalars()
            .one()
        )
        assert verdict.version == "2.1.0"
        assert verdict.previous_version == "2.0.0"


def test_recalculate_release_regressions_inert_without_version_column(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        # No app_version_column set: feature is inert and clears stale rows.
        session.add(
            ReleaseRegression(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                scope_type="event",
                scope_ref="stale",
                event_id=None,
                event_type_id=None,
                app_version_column="app_version",
                version="9.9.9",
                previous_version="9.8.0",
                kind="missing",
                observed_count=0,
                expected_count=10.0,
                ratio=0.0,
                share_prev=0.5,
                share_new=0.0,
                release_share=0.5,
                window_from=datetime(2026, 1, 1),
                window_to=datetime(2026, 1, 2),
            )
        )
        session.add(
            ReleaseComparability(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                scope_type="event",
                app_version_column="app_version",
                version="9.9.9",
                previous_version="9.8.0",
                comparable=False,
                reason="population_mismatch",
                emerging_share=0.9,
                max_emerging_share=0.25,
            )
        )
        session.commit()

        detected = metrics._recalculate_release_regressions(session, config)
        session.commit()
        assert detected == 0
        rows = (
            session.execute(
                select(ReleaseRegression).where(ReleaseRegression.scan_config_id == config.id)
            )
            .scalars()
            .all()
        )
        assert rows == []
        # A stale "cannot be judged yet" outliving the pass that produced it is
        # the same lie in the other direction.
        verdicts = (
            session.execute(
                select(ReleaseComparability).where(ReleaseComparability.scan_config_id == config.id)
            )
            .scalars()
            .all()
        )
        assert verdicts == []
