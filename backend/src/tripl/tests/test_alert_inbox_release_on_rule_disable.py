"""An Inbox decision must not outlive a rule disable.

Dispatch releases an acknowledged/resolved/false-positive incident only when
that scope's ``AlertRuleState`` closes. ``clear_rule_states`` (every "turn a
rule off" path) deletes those states, so it must release the decisions itself —
otherwise the next, genuinely new incident on the scope hashes to the same
correlation group after re-enabling and is silently dropped.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.alert_correlation_state import AlertCorrelationState
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_rule import AlertRule
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.scan_config import ScanConfig
from tripl.services.alerting.alerting_destinations import clear_rule_states
from tripl.tests._alert_digests import _BUCKET, _fire_anomaly, _seed
from tripl.tests._sqlite import enable_sqlite_foreign_keys
from tripl.worker.tasks.metrics import dispatch as metrics_dispatch


def _dispatch(session: Session, config: ScanConfig) -> list[uuid.UUID]:
    return metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)


async def _disable_rule(sync_db_path: Path, rule_id: object) -> None:
    """What ``update_rule(enabled=False)`` does, through the real async helper."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{sync_db_path}")
    enable_sqlite_foreign_keys(engine.sync_engine)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            rule = await session.get(AlertRule, rule_id)
            assert rule is not None
            await clear_rule_states(session, [rule.id])
            rule.enabled = False
            await session.commit()
    finally:
        await engine.dispose()


@pytest.mark.parametrize("inbox_status", ["acknowledged", "resolved", "false_positive"])
async def test_a_new_incident_after_disable_and_reenable_is_delivered(
    sync_db_path: Path, sync_session_factory: sessionmaker[Session], inbox_status: str
) -> None:
    with sync_session_factory() as session:
        config, _dest, rule, event_type = _seed(session, cron=None)
        _fire_anomaly(
            session, config, event_type, actual=200.0, bucket=_BUCKET - timedelta(hours=1)
        )
        first = _dispatch(session, config)
        assert len(first) == 1
        session.commit()
        group = session.execute(select(AlertDeliveryItem.correlation_group_id)).scalar_one()
        state = session.execute(
            select(AlertCorrelationState).where(AlertCorrelationState.correlation_group_id == group)
        ).scalar_one()
        state.status = inbox_status
        session.commit()
        rule_id = rule.id

    await _disable_rule(sync_db_path, rule_id)

    with sync_session_factory() as session:
        # The incident ends while the rule is off.
        session.execute(delete(MetricAnomaly))
        session.commit()
        _dispatch(session, config)
        session.commit()
        rule_row = session.get(AlertRule, rule_id)
        assert rule_row is not None
        rule_row.enabled = True
        session.commit()

        # A new incident on the same scope, later.
        _fire_anomaly(
            session, config, event_type, actual=300.0, bucket=_BUCKET + timedelta(hours=1)
        )
        delivered = _dispatch(session, config)
        session.commit()
        status = session.execute(
            select(AlertCorrelationState.status).where(
                AlertCorrelationState.correlation_group_id == group
            )
        ).scalar_one()
        assert len(delivered) == 1, f"new incident silenced; group status={status}"
        assert status == "open"


async def test_a_mute_survives_disable(
    sync_db_path: Path, sync_session_factory: sessionmaker[Session]
) -> None:
    """A mute is "not before T", not "this incident": clearing states keeps it."""
    with sync_session_factory() as session:
        config, _dest, rule, event_type = _seed(session, cron=None)
        _fire_anomaly(
            session, config, event_type, actual=200.0, bucket=_BUCKET - timedelta(hours=1)
        )
        _dispatch(session, config)
        session.commit()
        group = session.execute(select(AlertDeliveryItem.correlation_group_id)).scalar_one()
        state = session.execute(
            select(AlertCorrelationState).where(AlertCorrelationState.correlation_group_id == group)
        ).scalar_one()
        state.status = "muted"
        session.commit()
        rule_id = rule.id

    await _disable_rule(sync_db_path, rule_id)

    with sync_session_factory() as session:
        status = session.execute(
            select(AlertCorrelationState.status).where(
                AlertCorrelationState.correlation_group_id == group
            )
        ).scalar_one()
        assert status == "muted"
