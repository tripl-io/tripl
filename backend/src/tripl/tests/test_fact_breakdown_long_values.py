"""Two long breakdown values sharing their first 500 characters stay two rows.

``MetricValueBreakdown.breakdown_value`` holds 500 characters and the fact paths
cut the warehouse value to fit without merging, so two URLs differing only past
character 500 landed in one upsert with one conflict key: PostgreSQL refused the
statement ("ON CONFLICT DO UPDATE command cannot affect row a second time") and
the metric failed on every run, while SQLite silently kept one value.
"""

from __future__ import annotations

from pytest import MonkeyPatch
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.metric_value_breakdown import MetricValueBreakdown
from tripl.tests.test_metric_collector_column_guards import (  # noqa: F401 — fixture
    _b,
    _FactAdapter,
    _make_fact_metric,
    _patch_fact_collector,
    _seed_fact_table,
    _seed_project_and_ds,
    sync_session_factory,
)
from tripl.worker.tasks.metrics import metric_collect
from tripl.worker.tasks.metrics._helpers import MAX_BREAKDOWN_VALUE_LENGTH

_PREFIX = "https://example.test/landing?" + "x" * 480
_A = _PREFIX + "&utm=A"
_B = _PREFIX + "&utm=B"


def test_the_stored_key_of_a_long_value_is_distinct_stable_and_fits() -> None:
    assert _A[:MAX_BREAKDOWN_VALUE_LENGTH] == _B[:MAX_BREAKDOWN_VALUE_LENGTH]
    key_a = metric_collect._fact_breakdown_value(_A)
    key_b = metric_collect._fact_breakdown_value(_B)
    assert key_a != key_b
    assert key_a == metric_collect._fact_breakdown_value(_A)
    assert len(key_a) <= MAX_BREAKDOWN_VALUE_LENGTH
    assert len(key_b) <= MAX_BREAKDOWN_VALUE_LENGTH
    assert key_a.startswith(_PREFIX[:400])
    # A value that fits is stored as it is.
    assert metric_collect._fact_breakdown_value("ios") == "ios"
    assert metric_collect._fact_breakdown_value(None) == "None"


def test_two_values_that_share_a_500_character_prefix_are_both_stored(
    sync_session_factory: sessionmaker[Session],  # noqa: F811
    monkeypatch: MonkeyPatch,
) -> None:
    with sync_session_factory() as session:
        project, data_source = _seed_project_and_ds(session)
        fact_table = _seed_fact_table(session, project, data_source)
        def_id = str(_make_fact_metric(session, project, fact_table, breakdown_columns=["url"]).id)
    adapter = _FactAdapter(
        [(_b(10), 12.0)],
        columns=["ts", "amount", "user_id", "url"],
        breakdown_rows=[(_b(10), _A, False, _A, 8.0), (_b(10), _B, False, _B, 4.0)],
    )
    _patch_fact_collector(
        monkeypatch,
        session_factory=sync_session_factory,
        adapter=adapter,
        window=(_b(10), _b(11)),
    )

    metric_collect.collect_metric_definitions.run(def_id)

    with sync_session_factory() as session:
        stored = session.execute(select(MetricValueBreakdown)).scalars().all()
        assert sorted(row.value for row in stored) == [4.0, 8.0]
        assert len({row.breakdown_value for row in stored}) == 2
