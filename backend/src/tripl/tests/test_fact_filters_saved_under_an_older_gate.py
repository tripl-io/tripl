"""A fact-table row filter or metric filter saved before the gate got stricter.

The read-only gate (``validate_sql_fragment``) only ever refuses more, so a
filter that passed when it was saved can fail it today. Reading the fact table
must still work (the form has to load the filter so it can be fixed), saving it
again must refuse it, and collection must fail with the gate's own message
rather than "Scan failed due to an internal error.".
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from tripl.core.adapters.measure_validator import SqlDialect
from tripl.models.fact_table import FactTable
from tripl.schemas.fact_table import FactTableCreate, FactTableResponse, FactTableUpdate
from tripl.worker.tasks._errors import ScanError
from tripl.worker.tasks.metrics import _fact_conditions

# A quote after a backslash: today's gate refuses it, older ones did not.
_LEGACY_SQL = "path LIKE 'C:\\'"


def _create_payload(row_filter: dict[str, str]) -> dict[str, object]:
    return {
        "name": "orders",
        "display_name": "Orders",
        "sql": "SELECT ts FROM t",
        "timestamp_column": "ts",
        "row_filters": [row_filter],
    }


def test_a_stored_filter_the_gate_now_refuses_is_still_readable() -> None:
    now = datetime.now(UTC)
    response = FactTableResponse.model_validate(
        {
            "id": uuid.uuid4(),
            "project_id": uuid.uuid4(),
            "name": "orders",
            "display_name": "Orders",
            "description": "",
            "color": "#6366f1",
            "order": 0,
            "data_source_id": None,
            "sql": "SELECT ts FROM t",
            "timestamp_column": "ts",
            "columns": [],
            "identifier_columns": [],
            "row_filters": [{"name": "legacy", "sql": _LEGACY_SQL}],
            "created_at": now,
            "updated_at": now,
        }
    )

    assert response.row_filters[0].sql == _LEGACY_SQL


def test_creating_a_fact_table_with_that_filter_is_refused() -> None:
    with pytest.raises(ValidationError, match="Row filter 'legacy': Filter must not contain"):
        FactTableCreate.model_validate(_create_payload({"name": "legacy", "sql": _LEGACY_SQL}))


def test_saving_that_filter_again_is_refused() -> None:
    with pytest.raises(ValidationError, match="Row filter 'legacy': Filter must not contain"):
        FactTableUpdate.model_validate({"row_filters": [{"name": "legacy", "sql": _LEGACY_SQL}]})


def test_a_create_or_update_still_refuses_an_injected_filter() -> None:
    evil = {"name": "evil", "sql": "1=1 UNION SELECT secret FROM users"}
    with pytest.raises(ValidationError, match="disallowed keyword: UNION"):
        FactTableUpdate.model_validate({"row_filters": [evil]})
    with pytest.raises(ValidationError, match="disallowed keyword: UNION"):
        FactTableCreate.model_validate(_create_payload(evil))


def test_collecting_with_a_refused_named_filter_names_the_filter() -> None:
    fact_table = FactTable(row_filters=[{"name": "legacy", "sql": _LEGACY_SQL}])

    with pytest.raises(ScanError, match="row filter 'legacy': Filter must not contain"):
        _fact_conditions._resolve_combined_filter(
            fact_table,
            dialect=SqlDialect.clickhouse,
            row_filters=("legacy",),
            filter_sql=None,
        )


def test_collecting_with_a_refused_filter_sql_says_so() -> None:
    fact_table = FactTable(row_filters=[])

    with pytest.raises(ScanError, match="filter_sql: Filter must not contain"):
        _fact_conditions._resolve_combined_filter(
            fact_table,
            dialect=SqlDialect.clickhouse,
            row_filters=(),
            filter_sql=_LEGACY_SQL,
        )
