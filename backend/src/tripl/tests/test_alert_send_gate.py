"""The per-run dispatch and the overdue sweep decide a send through one gate.

An overdue scan is a candidate for both paths, on the same scope and the same
bucket, so every gate decision can be asked of each of them with one fixture.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.alerting_matching import SCOPE_SOURCE_FRESHNESS
from tripl.models.alert_correlation_state import AlertCorrelationState
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_pending_item import AlertPendingItem
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_state import AlertRuleState
from tripl.models.scan_config import ScanConfig
from tripl.services.alerting import rule_state_closing
from tripl.tests._freshness_scans import _now, _seed
from tripl.worker.tasks.metrics import dispatch, freshness_sweep

# (deliveries minted, items buffered)
Sent = tuple[int, int]
SendPath = Callable[[Session, ScanConfig], Sent]


def _dispatch(session: Session, config: ScanConfig) -> Sent:
    buffered: list[int] = []
    ids = dispatch._prepare_alert_deliveries(session, config, scan_job_id=None, buffered=buffered)
    return len(ids), sum(buffered)


def _sweep(session: Session, config: ScanConfig) -> Sent:
    summary = freshness_sweep._sweep_overdue_sources(session)
    assert summary["failed"] == 0
    return summary["alerts_queued"], summary["alerts_buffered"]


PATHS = pytest.mark.parametrize("path", [_dispatch, _sweep], ids=["dispatch", "sweep"])


def _seed_overdue(session: Session) -> tuple[ScanConfig, AlertRule, AlertDestination]:
    config, rule = _seed(
        session, last_event_age=timedelta(hours=6), last_collection_age=timedelta(hours=5)
    )
    destination = session.get(AlertDestination, rule.destination_id)
    assert destination is not None
    return config, rule, destination


def _add_state(
    session: Session,
    config: ScanConfig,
    rule: AlertRule,
    *,
    is_active: bool,
    notified_ago: timedelta | None,
    newer_bucket: bool,
) -> None:
    assert config.last_collection_at is not None
    session.add(
        AlertRuleState(
            rule_id=rule.id,
            scan_config_id=config.id,
            scope_type=SCOPE_SOURCE_FRESHNESS,
            scope_ref=str(config.id),
            is_active=is_active,
            opened_at=_now() - timedelta(days=3),
            closed_at=None if is_active else _now() - timedelta(days=1),
            last_notified_at=None if notified_ago is None else _now() - notified_ago,
            last_anomaly_bucket=config.last_collection_at
            - (timedelta(hours=1) if newer_bucket else timedelta()),
        )
    )
    session.commit()


_INSIDE = timedelta(hours=1)
_ELAPSED = timedelta(days=2)


@PATHS
@pytest.mark.parametrize("cadence", [False, True], ids=["immediate", "digest"])
@pytest.mark.parametrize(
    ("is_active", "notified_ago", "newer_bucket", "immediate_sends", "digest_sends"),
    [
        pytest.param(False, _INSIDE, True, False, True, id="reopened-inside-cooldown"),
        pytest.param(False, _ELAPSED, True, True, True, id="reopened-after-cooldown"),
        pytest.param(True, None, False, True, True, id="open-never-landed"),
        pytest.param(True, _INSIDE, True, False, True, id="open-newer-inside-cooldown"),
        pytest.param(True, _ELAPSED, True, True, True, id="open-newer-after-cooldown"),
        pytest.param(True, _ELAPSED, False, False, False, id="open-same-bucket"),
    ],
)
def test_a_known_scope_passes_the_same_gate_on_every_path(
    sync_session_factory: sessionmaker[Session],
    path: SendPath,
    cadence: bool,
    is_active: bool,
    notified_ago: timedelta | None,
    newer_bucket: bool,
    immediate_sends: bool,
    digest_sends: bool,
) -> None:
    with sync_session_factory() as session:
        config, rule, destination = _seed_overdue(session)
        if cadence:
            destination.delivery_schedule_cron = "0 9 * * *"
        _add_state(
            session,
            config,
            rule,
            is_active=is_active,
            notified_ago=notified_ago,
            newer_bucket=newer_bucket,
        )

        expected = (0, int(digest_sends)) if cadence else (int(immediate_sends), 0)
        assert path(session, config) == expected

        # Open/close tracking stays accurate whether or not anything was sent.
        state = session.execute(select(AlertRuleState)).scalar_one()
        assert state.is_active is True
        assert state.closed_at is None


@PATHS
@pytest.mark.parametrize("cadence", [False, True], ids=["immediate", "digest"])
def test_a_muted_rule_sends_nothing_but_keeps_its_state(
    sync_session_factory: sessionmaker[Session], path: SendPath, cadence: bool
) -> None:
    with sync_session_factory() as session:
        config, rule, destination = _seed_overdue(session)
        rule.muted_until = _now() + timedelta(hours=1)
        if cadence:
            destination.delivery_schedule_cron = "0 9 * * *"
        session.commit()

        assert path(session, config) == (0, 0)
        assert session.execute(select(AlertRuleState.is_active)).scalar_one() is True
        assert session.scalar(select(func.count()).select_from(AlertPendingItem)) == 0


@PATHS
@pytest.mark.parametrize(
    ("status", "acted_ago", "sends", "status_after"),
    [
        pytest.param("acknowledged", timedelta(), False, "acknowledged", id="ack-this-incident"),
        pytest.param("acknowledged", timedelta(days=9), True, "open", id="ack-older-incident"),
        pytest.param("resolved", timedelta(days=9), True, "open", id="resolved-older-incident"),
        pytest.param("muted", timedelta(days=9), False, "muted", id="muted-indefinitely"),
    ],
)
def test_an_inbox_decision_holds_or_is_released_the_same_way_on_every_path(
    sync_session_factory: sessionmaker[Session],
    path: SendPath,
    status: str,
    acted_ago: timedelta,
    sends: bool,
    status_after: str,
) -> None:
    with sync_session_factory() as session:
        config, rule, _destination = _seed_overdue(session)
        group_id: uuid.UUID = rule_state_closing.correlation_group_id(
            scan_config_id=config.id,
            rule_id=rule.id,
            scope_type=SCOPE_SOURCE_FRESHNESS,
            scope_ref=str(config.id),
            direction="drop",
        )
        session.add(
            AlertCorrelationState(
                project_id=config.project_id,
                correlation_group_id=group_id,
                status=status,
                acted_at=_now() - acted_ago,
            )
        )
        session.commit()

        assert path(session, config) == (int(sends), 0)
        assert session.execute(select(AlertCorrelationState.status)).scalar_one() == status_after


@PATHS
def test_both_paths_ask_the_one_gate(
    sync_session_factory: sessionmaker[Session],
    path: SendPath,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A change to the shared per-scope decision reaches both paths."""
    monkeypatch.setattr(dispatch, "_incident_fired_if_sending", lambda *_args, **_kwargs: None)
    with sync_session_factory() as session:
        config, _rule, _destination = _seed_overdue(session)
        assert path(session, config) == (0, 0)
