"""Every manual scan trigger locks its ScanConfig before looking for a live job.

SQLite cannot race two requests, so the statements themselves are checked.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlalchemy import event
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import ORMExecuteState, Session

from tripl.models.data_source import DataSource
from tripl.models.scan_config import ScanConfig
from tripl.schemas.scan_config import ScanMetricsReplayRequest
from tripl.services import scan_service
from tripl.tests.conftest import TestSessionLocal

_SLUG = "trigger-lock"


@pytest.mark.parametrize("trigger", ["scan", "event_groups", "metrics_replay"])
async def test_trigger_locks_the_config_before_the_job_check(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, trigger: str
) -> None:
    resp = await client.post(
        "/api/v1/projects", json={"name": "Lock", "slug": _SLUG, "description": ""}
    )
    assert resp.status_code == 201, resp.text

    async def _enqueue(*_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(id=str(uuid.uuid4()))

    monkeypatch.setattr(scan_service, "enqueue_in_tx", _enqueue)

    async with TestSessionLocal() as session:
        source = DataSource(name="lock-ds", db_type="clickhouse", host="h", database_name="d")
        session.add(source)
        await session.flush()
        config = ScanConfig(
            project_id=uuid.UUID(resp.json()["id"]),
            data_source_id=source.id,
            name="scan",
            base_query="SELECT 1",
            time_column="ts",
            interval="1h",
            event_group_rules=[{"name": "g"}],
        )
        session.add(config)
        await session.commit()
        config_id = config.id

    statements: list[str] = []

    def _record(state: ORMExecuteState) -> None:
        statements.append(str(state.statement.compile(dialect=postgresql.dialect())))

    event.listen(Session, "do_orm_execute", _record)
    try:
        async with TestSessionLocal() as session:
            if trigger == "scan":
                await scan_service.trigger_scan(session, _SLUG, config_id)
            elif trigger == "event_groups":
                await scan_service.trigger_event_groups_apply(session, _SLUG, config_id)
            else:
                end = datetime.now(UTC) - timedelta(days=1)
                await scan_service.trigger_metrics_replay(
                    session,
                    _SLUG,
                    config_id,
                    ScanMetricsReplayRequest(time_from=end - timedelta(hours=2), time_to=end),
                )
    finally:
        event.remove(Session, "do_orm_execute", _record)

    locks = [i for i, sql in enumerate(statements) if "FOR NO KEY UPDATE" in sql]
    job_reads = [i for i, sql in enumerate(statements) if "FROM scan_jobs" in sql]
    assert locks and job_reads
    assert locks[0] < job_reads[0]
    assert "FROM scan_configs" in statements[locks[0]]
