"""When a catalog metric that failed, or that has nothing to read, is collected again."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from _pytest.monkeypatch import MonkeyPatch
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.event_metric import EventMetric
from tripl.models.scan_config import ScanConfig
from tripl.tests._metrics_world import _create_scan_config, _current_hour_boundary
from tripl.tests._metrics_world import source_never_late as source_never_late
from tripl.worker.tasks._errors import ScanError
from tripl.worker.tasks.metrics import schedule as metrics_schedule


def _create_active_sql_metric(
    session: Session,
    config: ScanConfig,
    *,
    last_collection_status: str | None = None,
    updated_ago: timedelta = timedelta(minutes=10),
    stamp_failed_at: bool = True,
) -> uuid.UUID:
    """An active ``sql`` metric on a 1h interval that has never stored a value.

    ``stamp_failed_at=False`` produces a row that failed BEFORE
    ``last_collection_failed_at`` existed — the state every erroring metric is in
    the moment the migration lands, and what the cooldown's fallback is for.
    """
    from tripl.models.domain_enums import MetricKind, MetricStatus, ScanInterval
    from tripl.models.metric_definition import MetricDefinition

    definition = MetricDefinition(
        id=uuid.uuid4(),
        project_id=config.project_id,
        name=f"sql-metric-{uuid.uuid4().hex[:8]}",
        display_name="SQL Metric",
        kind=MetricKind.sql,
        data_source_id=config.data_source_id,
        config={"metric_sql": "SELECT t, 1 AS value FROM events", "time_column": "t"},
        interval=ScanInterval.h1,
        status=MetricStatus.active,
    )
    session.add(definition)
    session.commit()
    if last_collection_status is not None:
        definition.last_collection_status = last_collection_status
        # Explicit, so the cooldown is measured from a known point rather than
        # from whenever this fixture happened to commit. Both fields, because
        # the cooldown reads last_collection_failed_at and falls back to
        # updated_at — set only the latter and every test here would pass
        # through the fallback and prove nothing about the real path.
        stamped = datetime.now(UTC) - updated_ago
        definition.updated_at = stamped
        if stamp_failed_at:
            definition.last_collection_failed_at = stamped
        session.commit()
    return definition.id


def _run_definitions_dispatcher(monkeypatch: MonkeyPatch) -> tuple[dict[str, int], list[str]]:
    """Run check_metric_definitions_due against the test DB, capturing dispatches."""
    dispatched: list[str] = []
    monkeypatch.setattr(
        metrics_schedule.collect_metric_definitions,
        "delay",
        lambda metric_definition_id: dispatched.append(metric_definition_id),
    )
    return metrics_schedule.check_metric_definitions_due.run(), dispatched


def test_errored_catalog_metric_is_not_redispatched_on_the_next_tick(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """A catalog metric that cannot collect waits its own interval, like a config.

    ``_metric_definition_due`` reads max(MetricValue.bucket) and the completed
    window watermark, and a collection that dies writes NEITHER — so a permanently
    broken metric used to be re-dispatched every 300 s, the same retry storm on the
    same beat that the failure backoff removed from scan configs.
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        _create_active_sql_metric(
            session,
            config,
            last_collection_status=metrics_schedule.COLLECTION_STATUS_ERROR,
            # Well inside the one-interval (1h) cooldown the error earns.
            updated_ago=timedelta(minutes=10),
        )

    result, dispatched = _run_definitions_dispatcher(monkeypatch)

    assert result == {"checked": 1, "dispatched": 0}
    assert dispatched == []


def test_errored_catalog_metric_retries_once_its_interval_has_elapsed(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """The cooldown defers the retry; a fixed metric recovers on its own cadence."""
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        metric_id = _create_active_sql_metric(
            session,
            config,
            last_collection_status=metrics_schedule.COLLECTION_STATUS_ERROR,
            updated_ago=timedelta(minutes=90),
        )

    result, dispatched = _run_definitions_dispatcher(monkeypatch)

    assert result == {"checked": 1, "dispatched": 1}
    assert dispatched == [str(metric_id)]


def test_successful_catalog_metric_dispatches_without_any_cooldown(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """The cooldown keys on the ERROR marker only — a healthy metric is untouched."""
    from tripl.worker.tasks.metrics.metric_collect import COLLECTION_STATUS_SUCCESS

    with sync_session_factory() as session:
        config = _create_scan_config(session)
        metric_id = _create_active_sql_metric(
            session,
            config,
            last_collection_status=COLLECTION_STATUS_SUCCESS,
            updated_ago=timedelta(seconds=30),
        )

    result, dispatched = _run_definitions_dispatcher(monkeypatch)

    assert result == {"checked": 1, "dispatched": 1}
    assert dispatched == [str(metric_id)]


def test_errored_event_composition_metric_uses_the_no_interval_floor(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """A composition metric has no interval of its own, so it falls back to 1h.

    Its due check compares the composed values against the SOURCE event-metric
    buckets, neither of which a failed run moves — so it too was re-dispatched on
    every tick. Nothing is lost by waiting: the collector recomputes the whole
    stored series, so the deferred run produces exactly what each skipped one
    would have.
    """
    from tripl.models.domain_enums import MetricComposition, MetricKind, MetricStatus
    from tripl.models.metric_definition import MetricDefinition

    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        session.add(
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                event_type_id=config.event_type_id,
                bucket=_current_hour_boundary() - timedelta(hours=1),
                count=7,
            )
        )
        definition = MetricDefinition(
            id=uuid.uuid4(),
            project_id=config.project_id,
            name="composition-metric",
            display_name="Composition Metric",
            kind=MetricKind.event_composition,
            composition=MetricComposition.single,
            config={},
            interval=None,
            numerator_event_type_id=config.event_type_id,
            status=MetricStatus.active,
        )
        session.add(definition)
        session.commit()
        definition.last_collection_status = metrics_schedule.COLLECTION_STATUS_ERROR
        definition.updated_at = datetime.now(UTC) - timedelta(minutes=10)
        session.commit()
        metric_id = definition.id

    result, dispatched = _run_definitions_dispatcher(monkeypatch)

    assert result == {"checked": 1, "dispatched": 0}
    assert dispatched == []

    # Past the fallback floor it retries, so the metric is deferred, not dropped.
    with sync_session_factory() as session:
        reloaded = session.get(MetricDefinition, metric_id)
        assert reloaded is not None
        reloaded.updated_at = datetime.now(UTC) - metrics_schedule.NO_INTERVAL_ERROR_BACKOFF
        session.commit()

    result, dispatched = _run_definitions_dispatcher(monkeypatch)

    assert result == {"checked": 1, "dispatched": 1}
    assert dispatched == [str(metric_id)]


def test_the_cooldown_survives_an_unrelated_write_to_the_metric(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Editing a broken metric must not restart the cooldown you are waiting out.

    The cooldown used to measure from ``updated_at``, and ``TimestampMixin``
    carries ``onupdate=func.now()``, so ANY write moved it — including
    ``update_metric_definition``, which is what an operator runs to FIX the
    metric. Half an hour into a one-hour cooldown, changing the display name
    bought them another full hour.
    """
    from tripl.models.metric_definition import MetricDefinition

    with sync_session_factory() as session:
        config = _create_scan_config(session)
        metric_id = _create_active_sql_metric(
            session,
            config,
            last_collection_status=metrics_schedule.COLLECTION_STATUS_ERROR,
            updated_ago=timedelta(minutes=30),
        )

        definition = session.get(MetricDefinition, metric_id)
        assert definition is not None
        before = metrics_schedule._metric_definition_error_backoff(
            definition, now=datetime.now(UTC)
        )
        assert before is not None

        # The edit: any field, committed the ordinary way, which is what bumps
        # updated_at. Nothing here touches the collection state.
        definition.display_name = "Renamed while broken"
        session.commit()

        after = metrics_schedule._metric_definition_error_backoff(definition, now=datetime.now(UTC))

    assert after is not None
    waited_before, _ = before
    waited_after, _ = after
    # Same elapsed time either side of the edit, to the second. Under the old
    # reading waited_after collapsed to ~0 and the metric sat out a second hour.
    assert abs(waited_after - waited_before) < timedelta(seconds=5)
    assert waited_after >= timedelta(minutes=29)


def test_a_metric_that_failed_before_the_column_existed_still_cools_down(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The migration lands on rows already in the error state, carrying NULL.

    Reading NULL as "never failed" would release every one of them on the first
    tick after deploy — the retry storm this backoff exists to prevent, produced
    by the fix for it. They fall back to ``updated_at`` until their next real
    failure stamps the column.
    """
    from tripl.models.metric_definition import MetricDefinition

    with sync_session_factory() as session:
        config = _create_scan_config(session)
        metric_id = _create_active_sql_metric(
            session,
            config,
            last_collection_status=metrics_schedule.COLLECTION_STATUS_ERROR,
            updated_ago=timedelta(minutes=5),
            stamp_failed_at=False,
        )
        definition = session.get(MetricDefinition, metric_id)
        assert definition is not None
        assert definition.last_collection_failed_at is None
        backoff = metrics_schedule._metric_definition_error_backoff(
            definition, now=datetime.now(UTC)
        )

    assert backoff is not None, "a legacy error row must still be held back"
    waited, delay = backoff
    assert waited < delay


def test_no_error_path_can_set_the_status_without_the_timestamp() -> None:
    """The seventh call site, pinned before it is written.

    Six sites across two modules put a metric into the error state, and the
    cooldown is only correct if every one of them stamps the time too. This
    walks the source rather than trusting a convention: an assignment of
    ``COLLECTION_STATUS_ERROR`` anywhere but inside ``mark_collection_error`` is
    the bug.

    The seventh site arrived, and it was not a worker: a group-rule merge fails
    a metric whose two ratio operands have collapsed onto one event, and
    ``core`` may not import ``worker``. So ``mark_collection_error`` moved onto
    the model — and this walk had to move with it, or the one module now holding
    the real assignment would be the one module nobody checks. Adding
    ``metric_definition`` here is what keeps the guard honest; without it the
    test would have gone on passing while covering strictly less.
    """
    import ast

    from tripl.models import metric_definition as model_module
    from tripl.worker.tasks.metrics import metric_collect as collect_module
    from tripl.worker.tasks.metrics import schedule as schedule_module

    offenders: list[str] = []
    for module in (collect_module, schedule_module, model_module):
        path = Path(str(module.__file__))
        tree = ast.parse(path.read_text(encoding="utf-8"))
        # By line range, not by skipping the FunctionDef node: ``ast.walk``
        # yields every descendant independently, so passing over the definition
        # does not pass over the assignment inside it — which is how the first
        # version of this test flagged the one function allowed to do this.
        allowed: set[int] = set()
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.FunctionDef)
                and node.name == "mark_collection_error"
                and node.end_lineno is not None
            ):
                allowed |= set(range(node.lineno, node.end_lineno + 1))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign) or node.lineno in allowed:
                continue
            value = node.value
            if not (isinstance(value, ast.Name) and value.id == "COLLECTION_STATUS_ERROR"):
                continue
            targets = [
                target
                for target in node.targets
                if isinstance(target, ast.Attribute) and target.attr == "last_collection_status"
            ]
            if targets:
                offenders.append(f"{path.name}:{node.lineno}")

    assert not offenders, (
        "these set the error status directly instead of calling "
        f"mark_collection_error, so they leave the cooldown unstamped: {offenders}"
    )


def test_metric_error_cooldown_is_the_shared_backoff_curves_first_step(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Pins the two dispatchers to ONE curve instead of two drifting constants.

    The catalog path cannot count a failure streak (there is no job table for
    metrics), so it applies ``_failure_backoff_delay`` at the threshold. If that
    curve's first step ever changes, this must move with it rather than leaving
    the catalog metrics retrying on a private schedule.
    """
    from tripl.models.metric_definition import MetricDefinition

    hour = timedelta(hours=1)
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        metric_id = _create_active_sql_metric(
            session,
            config,
            last_collection_status=metrics_schedule.COLLECTION_STATUS_ERROR,
            updated_ago=timedelta(minutes=1),
        )
        definition = session.get(MetricDefinition, metric_id)
        assert definition is not None
        backoff = metrics_schedule._metric_definition_error_backoff(
            definition, now=datetime.now(UTC)
        )

    assert backoff is not None
    _waited, delay = backoff
    assert delay == metrics_schedule._failure_backoff_delay(
        metrics_schedule.FAILURE_BACKOFF_AFTER, hour
    )
    assert delay == hour  # the metric's own interval, spelled out


def _unbound_composition(session: Session, config, *, composition, **refs):
    """A composition metric whose operand refs are whatever the caller passes.

    Written directly rather than through the API because the schemas REQUIRE a
    numerator (and a denominator for ``ratio``), so the state under test is
    unreachable by hand — it is always the footprint of an ``ondelete="SET
    NULL"`` after a deleted event or event type.
    """
    from tripl.models.domain_enums import MetricKind, MetricStatus
    from tripl.models.metric_definition import MetricDefinition

    definition = MetricDefinition(
        id=uuid.uuid4(),
        project_id=config.project_id,
        name=f"composition-{uuid.uuid4().hex[:8]}",
        display_name="Composition",
        kind=MetricKind.event_composition,
        composition=composition,
        config={},
        interval=None,
        status=MetricStatus.active,
        **refs,
    )
    session.add(definition)
    session.commit()
    return definition


def test_a_composition_metric_with_no_operand_at_all_reports_a_failure(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The silent flatline, made loud.

    With both refs NULL there is no scope to read, and
    event_composition_binding_error refuses before any read. Structurally
    unable to produce a value is not the same as "nothing to produce yet", and
    only the second may stay quiet.
    """
    from tripl.models.domain_enums import MetricComposition
    from tripl.worker.tasks.metrics.metric_collect import _collect_event_composition

    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        definition = _unbound_composition(
            session,
            config,
            composition=MetricComposition.single,
            numerator_event_id=None,
            numerator_event_type_id=None,
        )
        with pytest.raises(ScanError) as excinfo:
            _collect_event_composition(session, definition=definition)

    assert "numerator" in str(excinfo.value)


def test_a_ratio_whose_denominator_lost_its_binding_reports_a_failure(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """And it raises BEFORE writing, so the stored series is not erased.

    A ratio with a live numerator and a dead denominator divides every bucket by
    nothing, yielding a dict of Nones — which is not empty, so the collector ran
    on to delete the existing window and then wrote none of it back. The guard
    has to come first or "make the failure visible" costs the user their data.
    """
    from tripl.models.domain_enums import MetricComposition
    from tripl.worker.tasks.metrics.metric_collect import _collect_event_composition

    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        definition = _unbound_composition(
            session,
            config,
            composition=MetricComposition.ratio,
            numerator_event_type_id=config.event_type_id,
            denominator_event_id=None,
            denominator_event_type_id=None,
        )
        with pytest.raises(ScanError) as excinfo:
            _collect_event_composition(session, definition=definition)

    assert "denominator" in str(excinfo.value)


def test_a_bound_composition_metric_with_no_rows_yet_stays_quiet(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The boundary the guard must not cross.

    A metric pointed at a real event type that simply has not been collected
    yet is legitimately zero. Raising here would turn every newly created
    metric red before its first scan.
    """
    from tripl.models.domain_enums import MetricComposition
    from tripl.worker.tasks.metrics.metric_collect import _collect_event_composition

    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        definition = _unbound_composition(
            session,
            config,
            composition=MetricComposition.single,
            numerator_event_type_id=config.event_type_id,
        )
        assert _collect_event_composition(session, definition=definition) == {
            "values": 0,
            "grids": 0,
        }


def test_an_unbound_composition_metric_stays_due_so_it_can_report(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Without this the guard would never fire.

    Due is checked before anything else, and a metric with no operand has no
    source bucket — so the old due check returned False forever and the
    collector was never asked. That is the half of the bug that made the
    flatline permanent rather than merely quiet.
    """
    from tripl.models.domain_enums import MetricComposition

    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        unbound = _unbound_composition(
            session,
            config,
            composition=MetricComposition.single,
            numerator_event_id=None,
            numerator_event_type_id=None,
        )
        bound = _unbound_composition(
            session,
            config,
            composition=MetricComposition.single,
            numerator_event_type_id=config.event_type_id,
        )

        assert metrics_schedule._event_composition_due(session, unbound) is True
        # ...and a properly bound metric with no newer source bucket is not.
        assert metrics_schedule._event_composition_due(session, bound) is False
