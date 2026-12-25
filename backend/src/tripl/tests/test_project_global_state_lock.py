"""Project-global alert states are read under a row lock.

SQLite ignores ``FOR UPDATE`` and admits one writer, so the lock is pinned on
the statements dispatch issues, compiled for PostgreSQL.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import ORMExecuteState, Session, sessionmaker

from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_state import AlertRuleState
from tripl.models.domain_enums import MetricScopeType
from tripl.models.scan_config import ScanConfig
from tripl.tests.test_metric_state_creation_race import (
    _seed_metric_alerting,
    sync_session_factory,  # noqa: F401
)
from tripl.worker.tasks.metrics import dispatch as metrics_dispatch


def _state_reads(session: Session, config: ScanConfig) -> list[Any]:
    """Every SELECT over ``alert_rule_state`` one dispatch run issues."""
    reads: list[Any] = []

    def _capture(context: ORMExecuteState) -> None:
        if context.is_select:
            compiled = context.statement.compile(dialect=postgresql.dialect())
            if f"FROM {AlertRuleState.__tablename__}" in str(compiled):
                reads.append(compiled)

    event.listen(session, "do_orm_execute", _capture)
    try:
        metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
    finally:
        event.remove(session, "do_orm_execute", _capture)
    return reads


@pytest.mark.parametrize("rule_count", [1, 3])
def test_one_ordered_locking_read_covers_every_project_global_state(
    sync_session_factory: sessionmaker[Session],  # noqa: F811
    rule_count: int,
) -> None:
    with sync_session_factory() as session:
        config, rule, scope_ref, bucket = _seed_metric_alerting(session)
        rule_ids = {rule.id}
        for index in range(rule_count - 1):
            extra = AlertRule(
                id=uuid.uuid4(),
                destination_id=rule.destination_id,
                name=f"Extra {index}",
                include_metrics=True,
            )
            session.add(extra)
            rule_ids.add(extra.id)
        session.flush()
        # The lock covers rows that exist; a missing one is claimed by INSERT
        # and re-read by key without it.
        session.add_all(
            AlertRuleState(
                rule_id=rule_id,
                scan_config_id=None,
                scope_type=MetricScopeType.metric,
                scope_ref=scope_ref,
                is_active=True,
                opened_at=bucket,
                last_anomaly_bucket=bucket,
                last_notified_at=bucket,
            )
            for rule_id in rule_ids
        )
        session.commit()
        session.expire_all()

        reads = _state_reads(session, config)

        locked = [read for read in reads if "FOR UPDATE" in str(read)]
        assert len(locked) == 1, "one lock statement for the whole run"
        sql = str(locked[0])
        assert "scan_config_id IS NULL" in sql
        assert (
            "ORDER BY alert_rule_states.rule_id, alert_rule_states.scope_type, "
            "alert_rule_states.scope_ref" in sql
        )
        bound = {
            item
            for value in locked[0].params.values()
            if isinstance(value, list | tuple | set | frozenset)
            for item in value
        }
        assert set(metrics_dispatch.PROJECT_GLOBAL_SCOPE_TYPES) <= bound
        assert rule_ids <= bound
        # No other read of the project-global partition bypasses the lock.
        assert all("scan_config_id IS NULL" not in str(r) for r in reads if r is not locked[0])
