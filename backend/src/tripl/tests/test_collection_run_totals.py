"""One collection's totals: chunk counters, and the catalog counters of its report."""

import uuid
from collections import Counter
from dataclasses import fields
from datetime import UTC, datetime
from typing import Any

import pytest

from tripl.core.analyzers.event_generator import GenerationResult
from tripl.core.intervals import get_interval
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_job import ScanJob
from tripl.worker.tasks.metrics import tasks as metrics_tasks
from tripl.worker.tasks.metrics.catalog_sync import CatalogSyncResult
from tripl.worker.tasks.metrics.chunk_processing import ChunkStats

_WINDOW = (datetime(2026, 1, 1, 10, tzinfo=UTC), datetime(2026, 1, 1, 12, tzinfo=UTC))


@pytest.mark.parametrize("name", [item.name for item in fields(ChunkStats)])
def test_every_chunk_statistic_reaches_the_totals(name: str) -> None:
    empty = getattr(ChunkStats(), name)
    if isinstance(empty, int):
        chunks: list[Any] = [2, 3]
        expected: Any = 5
    elif isinstance(empty, Counter):
        chunks = [Counter(a=1, b=2), Counter(b=3, c=4)]
        expected = {"a": 1, "b": 5, "c": 4}
    else:
        chunks = [{"a", "b"}, {"b", "c"}]
        expected = {"a", "b", "c"}

    totals = ChunkStats()
    for value in chunks:
        totals.add(ChunkStats(**{name: value}))

    assert getattr(totals, name) == expected
    untouched = [item.name for item in fields(ChunkStats) if item.name != name]
    assert all(not getattr(totals, other) for other in untouched)


def _summary(catalog: CatalogSyncResult) -> dict[str, object]:
    # A replay, so the summary asks the database nothing.
    run = metrics_tasks._CollectionRun(
        session=None,  # type: ignore[arg-type]
        config=ScanConfig(id=uuid.uuid4(), project_id=uuid.uuid4(), interval="1h"),
        job=ScanJob(id=uuid.uuid4()),
        adapter=None,  # type: ignore[arg-type]
        visible_signals_before=set(),
        columns=[],
        regular_cols=[],
        json_cols=[],
        json_value_path_map={},
        scan_row_limit=1,
        metrics_row_limit=1,
        interval=get_interval("1h"),
        window_opened_at=_WINDOW[1],
        time_from=_WINDOW[0],
        time_to=_WINDOW[1],
        is_replay=True,
        chunks=[_WINDOW],
        resumed_chunks=0,
        catalog_window=_WINDOW,
        catalog_window_declared=False,
        catalog=catalog,
    )
    return metrics_tasks._summarise(run, metrics_tasks._DetectionOutcome(freshness_status="fresh"))


@pytest.mark.parametrize(
    ("counter", "key", "expected"),
    [
        ("events_created", "events_created", 5),
        ("events_skipped", "events_skipped", 5),
        ("events_grouped", "events_grouped", 5),
        ("variables_created", "variables_created", 5),
        # One query's columns, seen by every group: the widest, not the sum.
        ("columns_analyzed", "columns_analyzed", 3),
    ],
)
@pytest.mark.parametrize("shape", ["groups", "single_and_group"])
def test_the_report_counts_every_generation_result(
    counter: str, key: str, expected: int, shape: str
) -> None:
    first = GenerationResult(**{counter: 2}, details=["first"])  # type: ignore[arg-type]
    second = GenerationResult(**{counter: 3}, details=["second"])  # type: ignore[arg-type]
    catalog = (
        CatalogSyncResult(gen_results={"a": first, "b": second})
        if shape == "groups"
        else CatalogSyncResult(single_result=first, gen_results={"b": second})
    )

    summary = _summary(catalog)

    assert summary[key] == expected
    assert summary["details"] == ["first", "second"]


def test_a_run_without_generation_results_reports_zeros() -> None:
    summary = _summary(CatalogSyncResult())

    assert (summary["events_created"], summary["columns_analyzed"]) == (0, 0)
    assert summary["details"] == []
