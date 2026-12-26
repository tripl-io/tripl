"""A demo built before the demo warehouse has a source nothing serves.

The demo still opens; anything that would query its ``synthetic`` source answers
with the one sentence that says to reset the demo, on every path that reports a
warehouse failure to a user.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

# Entering ``tripl.worker.tasks`` any other way hits an import cycle.
import tripl.worker.app  # noqa: F401
from tripl.core.adapters.errors import WarehouseCapabilityError
from tripl.core.adapters.registry import adapter_class, build_adapter
from tripl.models.data_source import DataSource
from tripl.services.metrics import fact_table_introspection_service, metric_preview_service
from tripl.services.scans import datasource_schema_service, datasource_service
from tripl.worker.db import _build_adapter
from tripl.worker.tasks._errors import user_facing_error

ADVICE = "Reset the demo"


def _source(extra_params: dict[str, object] | None) -> DataSource:
    return DataSource(
        id=uuid.uuid4(),
        name="Demo",
        db_type="synthetic",
        host="synthetic",
        port=0,
        database_name="synthetic",
        username="",
        password_encrypted="",
        extra_params=extra_params,
    )


@pytest.mark.parametrize(
    "extra_params",
    [None, {}, {"spike_event": "Home Screen View", "spike_hour": "2026-03-04T13:00:00+00:00"}],
)
@pytest.mark.parametrize("build", [build_adapter, _build_adapter, metric_preview_service._connect])
def test_every_way_to_open_the_source_says_to_reset_the_demo(
    build: Callable[[DataSource], object], extra_params: dict[str, object] | None
) -> None:
    with pytest.raises(WarehouseCapabilityError, match=ADVICE) as refusal:
        build(_source(extra_params))
    # What a failed scan, collection or preview stores for its reader.
    assert ADVICE in user_facing_error(refusal.value)
    assert ADVICE in metric_preview_service._warehouse_error_message(refusal.value)


def test_the_connection_test_says_to_reset_the_demo() -> None:
    success, message = datasource_service._run_adapter_test(_source(None))
    assert success is False
    assert ADVICE in message


def test_the_fact_table_preview_says_to_reset_the_demo() -> None:
    with pytest.raises(
        fact_table_introspection_service.FactTableIntrospectionError, match=ADVICE
    ) as refusal:
        fact_table_introspection_service._run_introspection(_source(None), "SELECT 1")
    assert type(refusal.value) is fact_table_introspection_service.FactTableIntrospectionError


async def test_the_schema_browser_says_to_reset_the_demo(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fetch(session: AsyncSession, ds_id: uuid.UUID) -> DataSource:
        return _source(None)

    monkeypatch.setattr(datasource_schema_service, "_fetch_data_source", fetch)
    with pytest.raises(HTTPException, match=ADVICE) as refusal:
        await datasource_schema_service.get_schema_tables(AsyncSession(), uuid.uuid4())
    assert refusal.value.status_code == 422


def test_the_source_names_no_adapter_class() -> None:
    with pytest.raises(ValueError, match="Unsupported db_type: synthetic"):
        adapter_class("synthetic")
