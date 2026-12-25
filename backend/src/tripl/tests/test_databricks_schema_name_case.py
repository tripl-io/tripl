"""Schema browse matches configured Databricks schema names whatever their case."""

from __future__ import annotations

import pytest

from tripl.tests.test_databricks_adapter import make_adapter


@pytest.mark.parametrize(
    ("default", "allowlist"),
    [
        ("Analytics", ("Marts",)),
        ("ANALYTICS", ("MARTS", "Analytics")),
        ("analytics", ("marts", "Marts", "ANALYTICS")),
    ],
)
def test_configured_schema_names_match_the_catalog_in_any_case(
    default: str, allowlist: tuple[str, ...]
) -> None:
    adapter, conn = make_adapter()
    adapter._schema = default
    adapter._schema_allowlist = allowlist
    conn.answers = [
        (
            [],
            [
                ("analytics", "events", "time", "TIMESTAMP"),
                ("marts", "orders", "id", "BIGINT"),
            ],
        )
    ]

    tables = adapter.get_schema_tables()

    _sql, params = conn.statements[0]
    assert params == {"p0": "analytics", "p1": "marts"}
    assert [t.name for t in tables] == ["events", "marts.orders"]
