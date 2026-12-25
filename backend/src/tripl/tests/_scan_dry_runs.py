"""A scan dry run over a fake adapter."""

import uuid
from datetime import datetime

from tripl.core.adapters.base import ColumnInfo
from tripl.core.adapters.registry import set_adapter_factory
from tripl.models import DataSource, Project, ScanConfig
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.scan_dry_run_job import ScanDryRunJob
from tripl.worker.db import set_worker_session_factory
from tripl.worker.tasks import scan_dry_run as dry_run_tasks


class _FakeAdapter:
    """Two string columns and whatever breakdown rows the test hands it.

    Row layout is ``BaseAdapter.get_full_breakdown``'s: regular values, then the
    JSON path arrays, then the kept JSON values, then ``_cnt`` last.
    """

    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def test_connection(self) -> bool:
        return True

    def get_columns(self, base_query: str) -> list[ColumnInfo]:
        return [
            ColumnInfo(name="screen", type_name="String"),
            ColumnInfo(name="action", type_name="String"),
        ]

    def get_full_breakdown(
        self,
        base_query: str,
        regular_columns: list[str],
        json_columns: list[str],
        json_value_paths: dict[str, list[str]] | None = None,
        time_column: str | None = None,
        time_from: datetime | None = None,
        time_to: datetime | None = None,
        limit: int = 50000,
    ) -> tuple[list[str], list[str], list[str], list[tuple[object, ...]]]:
        return (["screen", "action"], [], [], self._rows[:limit])

    def close(self) -> None:
        return None


def _seed(
    session_factory,
    *,
    event_name_format: str | None = None,
    sample_row_limit: int = 5000,
) -> tuple[uuid.UUID, uuid.UUID]:
    """A project with one event type, two fields, and a saved scan config."""
    project_id = uuid.uuid4()
    data_source_id = uuid.uuid4()
    event_type_id = uuid.uuid4()
    scan_config_id = uuid.uuid4()
    job_id = uuid.uuid4()

    with session_factory() as session:
        session.add_all(
            [
                Project(id=project_id, name="P", slug="p", description=""),
                DataSource(
                    id=data_source_id,
                    name="DS",
                    db_type="clickhouse",
                    host="localhost",
                    port=8123,
                    database_name="default",
                    username="default",
                    password_encrypted="",
                ),
                EventType(
                    id=event_type_id,
                    project_id=project_id,
                    name="pv",
                    display_name="Page View",
                    description="",
                ),
            ]
        )
        session.flush()
        session.add_all(
            [
                FieldDefinition(
                    id=uuid.uuid4(),
                    event_type_id=event_type_id,
                    name=name,
                    display_name=name,
                    field_type="string",
                    order=order,
                )
                for order, name in enumerate(("screen", "action"))
            ]
        )
        session.add(
            ScanConfig(
                id=scan_config_id,
                project_id=project_id,
                data_source_id=data_source_id,
                event_type_id=event_type_id,
                name="dry",
                base_query="SELECT * FROM events",
                event_name_format=event_name_format,
                cardinality_threshold=100,
            )
        )
        session.add(
            ScanDryRunJob(
                id=job_id,
                project_id=project_id,
                scan_config_id=scan_config_id,
                sample_row_limit=sample_row_limit,
                status="pending",
            )
        )
        session.commit()
    return job_id, project_id


def _run(session_factory, adapter: _FakeAdapter, job_id: uuid.UUID) -> dict:
    set_worker_session_factory(session_factory)
    set_adapter_factory(lambda ds: adapter)
    return dry_run_tasks.dry_run_scan_config_async.run(str(job_id))
