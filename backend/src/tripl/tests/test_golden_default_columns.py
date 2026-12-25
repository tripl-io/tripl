"""Which column values a golden snapshot leaves out."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import JSON, Boolean, Column, Float, Integer, String, false, func, text, true
from sqlalchemy.types import TypeEngine

from tripl.models import Base
from tripl.tests._golden import _is_unset


@pytest.mark.parametrize(
    ("column_type", "server_default", "stored", "changed"),
    [
        (String(16), "immediate", "immediate", "settled"),
        (String(16), "0", "0", "1"),
        (String(16), text("'immediate'"), "immediate", "settled"),
        (Integer(), "1440", 1440, 0),
        (Integer(), text("3"), 3, 4),
        (Float(), "0", 0.0, 0.5),
        (Float(), "1.5", 1.5, 0.0),
        (Boolean(), "true", True, False),
        (Boolean(), "false", False, True),
        (Boolean(), true(), True, False),
        (Boolean(), false(), False, True),
        (JSON(), '["a"]', ["a"], ["b"]),
        (JSON(), text("""'{"a": 1}'"""), {"a": 1}, {"a": 2}),
    ],
)
def test_literal_server_default_is_left_out(
    column_type: TypeEngine[Any], server_default: Any, stored: object, changed: object
) -> None:
    column: Column[Any] = Column("new", column_type, server_default=server_default)

    assert _is_unset(column, stored)
    assert not _is_unset(column, changed)


def test_the_model_default_wins_over_the_server_default() -> None:
    column: Column[Any] = Column("new", Boolean, default=True, server_default="false")

    assert _is_unset(column, True)
    assert not _is_unset(column, False)


@pytest.mark.parametrize("server_default", [None, func.random()])
@pytest.mark.parametrize("value", ["x", 7, 0, False])
def test_a_value_without_a_literal_default_is_kept(server_default: Any, value: object) -> None:
    assert not _is_unset(Column("new", Integer, server_default=server_default), value)


@pytest.mark.parametrize(
    ("table", "column", "stored"),
    [
        ("metric_anomalies", "effective_stddev", 0.0),
        ("metric_anomalies", "notification_timing", "immediate"),
        ("metric_anomalies", "detector_kind", "phase"),
        ("metric_breakdown_anomalies", "kind", "volume"),
        ("metric_breakdown_anomalies", "effective_stddev", 0.0),
        ("metric_breakdown_anomalies", "detector_kind", "phase"),
    ],
)
def test_model_columns_with_only_a_server_default(table: str, column: str, stored: object) -> None:
    assert _is_unset(Base.metadata.tables[table].c[column], stored)
