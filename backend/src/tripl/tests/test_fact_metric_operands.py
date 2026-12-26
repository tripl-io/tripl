"""Which fact tables a stored fact metric reads, for every shape its config can have."""

import uuid

import pytest

from tripl.models.metric_definition import MetricDefinition
from tripl.services.metrics.fact_table_dependents import (
    metric_fact_table_ids,
    metric_named_filters,
    metric_operands,
)
from tripl.services.metrics.metric_definition_service import _persisted_fact_table_id

A, B = uuid.uuid4(), uuid.uuid4()


def _operand(table_id: object, name: str) -> dict[str, object]:
    return {"fact_table_id": table_id, "row_filters": [name]}


# (column, config) -> tables read, the table its breakdowns group by, and the
# filter names guarded on table A.
@pytest.mark.parametrize(
    ("column", "config", "tables", "breakdown_table", "guarded_on_a"),
    [
        pytest.param(A, {"row_filters": ["own"]}, {A}, A, {"own"}, id="single"),
        pytest.param(B, {"row_filters": ["own"]}, {B}, B, set(), id="single-elsewhere"),
        pytest.param(None, {"row_filters": ["own"]}, set(), None, {"own"}, id="single-no-table"),
        pytest.param(None, None, set(), None, set(), id="no-config"),
        pytest.param(A, ["corrupt"], {A}, A, set(), id="config-is-not-an-object"),
        pytest.param(
            None,
            {"numerator": _operand(str(A), "n"), "denominator": _operand(str(B), "d")},
            {A, B},
            A,
            {"n"},
            id="ratio",
        ),
        pytest.param(
            B,
            {"numerator": _operand(str(B), "n"), "denominator": _operand(A, "d")},
            {A, B},
            B,
            {"d"},
            id="ratio-numerator-repeated-as-column",
        ),
        # An operand whose table cannot be told stays guarded on every table.
        pytest.param(
            None,
            {"numerator": _operand("corrupt", "n"), "denominator": _operand(str(B), "d")},
            {B},
            None,
            {"n"},
            id="ratio-corrupt-numerator",
        ),
        pytest.param(
            None,
            {"numerator": _operand(str(B), "n"), "denominator": _operand(None, "d")},
            {B},
            B,
            {"d"},
            id="ratio-denominator-without-table",
        ),
        pytest.param(
            None,
            {"numerator": "corrupt", "denominator": _operand(str(A), "d")},
            {A},
            None,
            {"d"},
            id="ratio-numerator-is-not-an-object",
        ),
    ],
)
def test_every_reader_agrees_on_the_operands(
    column: uuid.UUID | None,
    config: object,
    tables: set[uuid.UUID],
    breakdown_table: uuid.UUID | None,
    guarded_on_a: set[str],
) -> None:
    metric = MetricDefinition(kind="fact", fact_table_id=column, config=config)

    assert metric_fact_table_ids(metric) == tables
    assert _persisted_fact_table_id(metric) == breakdown_table
    assert metric_named_filters(metric, fact_table_id=A) == guarded_on_a
    assert metric_operands(metric)[0][:2] == (None, column)


@pytest.mark.parametrize("kind", ["sql", "event_composition"])
def test_a_metric_of_another_kind_reads_no_fact_table(kind: str) -> None:
    metric = MetricDefinition(kind=kind, fact_table_id=A, config={"numerator": _operand(B, "n")})

    assert metric_fact_table_ids(metric) == set()
