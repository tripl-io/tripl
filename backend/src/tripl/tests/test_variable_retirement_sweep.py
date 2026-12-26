"""A scheduled collection retires scan-created variables that nothing refers to."""

import uuid

import pytest
from _pytest.monkeypatch import MonkeyPatch
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.registry import set_adapter_factory
from tripl.core.analyzers.event_generator import GenerationResult
from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.models.variable import Variable
from tripl.tests._metrics_world import (
    _create_scan_config,
    _sampling_warehouse,
    _seed_scan_created_variable,
)
from tripl.tests._metrics_world import source_never_late as source_never_late
from tripl.worker import variable_sweep
from tripl.worker.tasks.metrics import catalog_sync as metrics_catalog_sync
from tripl.worker.tasks.metrics import tasks as metrics


def _seed_event_value_naming(session: Session, config: ScanConfig, *, token: str) -> None:
    """One stored event field value holding ``${token}`` — the reference check's input."""
    assert config.event_type_id is not None
    field = FieldDefinition(
        id=uuid.uuid4(),
        event_type_id=config.event_type_id,
        name=f"field_{token}",
        display_name="Field",
        field_type="string",
        is_required=False,
        description="",
    )
    event = Event(
        id=uuid.uuid4(),
        project_id=config.project_id,
        event_type_id=config.event_type_id,
        name=f"Uses {token}",
        description="",
        status="implemented",
    )
    session.add_all([field, event])
    session.flush()
    session.add(
        EventFieldValue(
            id=uuid.uuid4(),
            event_id=event.id,
            field_definition_id=field.id,
            value=f"${{{token}}}",
        )
    )
    session.commit()


def test_scheduled_collection_retires_the_variables_nothing_refers_to(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """the path that mints variables on a schedule must also sweep them.

    ``run_scan`` — the MANUALLY triggered path — was the sweep's only worker call
    site, while the production shape the sweep was written for (a JSON map column
    keyed by user-typed text) is collected hourly by this task and scanned by
    hand approximately never. So the catalog every user-facing doc promises
    self-heals only ever grew, one permanent row per key.

    Every variable here carries the scan's provenance description, so the only
    thing separating them is USE: ``plan`` still has its ``${token}`` in a stored
    event field value, ``adana`` is the fossil of a JSON key that stopped
    arriving, ``campaign`` the fossil of a plain column whose token is gone.

    ``scan_lookback_hours`` is set so BOTH fossils go: with a declared lookback
    the operator has said which window represents their tracking plan, and the
    run sweeps scalar-derived variables as well as JSON-derived ones. Without
    it only the JSON-derived fossil would be taken — see
    ``test_scheduled_run_defers_scalar_derived_variables_without_a_declared_lookback``
    for the half that waits and
    ``test_scheduled_run_sweeps_json_derived_variables_without_a_declared_lookback``
    for the half that does not.
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        config.scan_lookback_hours = 168
        session.commit()
        fossil = _seed_scan_created_variable(
            session, config, source_name="payload.user.adana", column_type="json"
        )
        scalar_fossil = _seed_scan_created_variable(
            session, config, source_name="campaign", column_type="string"
        )
        live = _seed_scan_created_variable(
            session, config, source_name="payload.user.plan", column_type="json"
        )
        _seed_event_value_naming(session, config, token="plan")
        config_id = str(config.id)
        project_id = config.project_id
        fossil_id = fossil.id
        scalar_fossil_id = scalar_fossil.id
        live_id = live.id

    set_adapter_factory(lambda ds: _sampling_warehouse())
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: object()
    )
    monkeypatch.setattr(
        metrics_catalog_sync,
        "generate_events",
        lambda *args, **kwargs: GenerationResult(columns_analyzed=1),
    )

    result = metrics.collect_metrics.run(config_id)

    # DISABLE-THE-FIX: delete the ``retire_unused_variables`` call from
    # ``collect_metrics`` and this reads 0 and both rows below are still there —
    # which is the state production was found in. Pass
    # ``include_scalar_derived=False`` regardless of the lookback and it reads
    # 1, with ``campaign`` still there.
    assert result["variables_retired"] == 2
    with sync_session_factory() as session:
        surviving = set(
            session.execute(select(Variable.id).where(Variable.project_id == project_id)).scalars()
        )
    assert fossil_id not in surviving
    assert scalar_fossil_id not in surviving
    # The predicate, not a blanket delete: a live ``${token}`` keeps its row.
    assert live_id in surviving
    # And the run says so where an operator reads it, in ``run_scan``'s words.
    details = result["details"]
    assert isinstance(details, list)
    assert "Retired 2 unused variables no event refers to" in details


def test_replay_does_not_retire_variables(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """A replay skips catalog sync, so it must never judge which variables are unused.

    ``sync_catalog`` does not run on a replay — no cardinality analysis, no
    generation — so the run holds no fresh evidence about which paths a row
    still carries, and its window is historical by definition. Sweeping there
    would delete on the strength of a scan that did not happen. The gate is the
    same ``is_replay`` that already guards the catalog sync and the reindex.
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        job = ScanJob(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            status=ScanJobStatus.pending.value,
        )
        session.add(job)
        session.commit()
        fossil = _seed_scan_created_variable(session, config, source_name="payload.user.adana")
        config_id = str(config.id)
        job_id = str(job.id)
        fossil_id = fossil.id

    set_adapter_factory(lambda ds: _sampling_warehouse())
    monkeypatch.setattr(
        metrics_catalog_sync,
        "analyze_cardinality",
        lambda *args, **kwargs: pytest.fail("replay must not run cardinality analysis"),
    )
    monkeypatch.setattr(
        metrics_catalog_sync,
        "generate_events",
        lambda *args, **kwargs: pytest.fail("replay must not sync catalog events"),
    )

    result = metrics.collect_metrics.run(
        config_id,
        job_id,
        time_from="2026-01-01T08:00:00+00:00",
        time_to="2026-01-01T10:00:00+00:00",
    )

    assert result["mode"] == "metrics_replay"
    # The unreferenced row a scheduled run would take survives a replay.
    with sync_session_factory() as session:
        assert session.get(Variable, fossil_id) is not None
    # ABSENT, not zero. A ``0`` here would read as "swept, found nothing" rather
    # than "did not sweep" — precisely how ``variable_values_touched`` reading 0
    # on every scheduled run hid the 2026-08-31 stall for weeks.
    assert "variables_retired" not in result


def test_the_sweep_reports_the_rows_it_deleted_not_the_rows_it_planned(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """A run that lost the race deleted nothing and must not claim otherwise.

    The sweep is PROJECT-wide but ``collect_metrics`` is per-config, and
    ``check_metrics_due`` dispatches every due config as an independent Celery
    task: its advisory lock serialises the dispatch LOOP, and the "an active job
    is still in progress" check is ``_get_active_scan_jobs(session, config.id)``
    — per config. Two configs of one project on the same interval therefore run
    in parallel, both compute the same retirable set, and only one ``DELETE``
    matches anything. Returning ``len(plan.retirable)`` had both of them report
    the full count in the summary an operator reads and in the log line an
    operator greps.

    The rival's commit is modelled by removing the rows through the task's own
    session between the plan and the ``DELETE``. What is under test is that a
    statement matching nothing contributes nothing — not SQLite's locking — and
    driving a second connection into a write lock mid-transaction would be
    testing the harness instead.

    DISABLE-THE-FIX: restore ``return len(plan.retirable)`` and the first
    assertion reads 1.
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        config.scan_lookback_hours = 24
        fossil = _seed_scan_created_variable(session, config, source_name="payload.user.adana")
        project_id = config.project_id
        fossil_id = fossil.id

    real_plan_retirement = variable_sweep.plan_retirement

    with sync_session_factory() as session:

        def plan_then_lose_the_race(*args: object, **kwargs: object):
            plan = real_plan_retirement(*args, **kwargs)
            session.execute(delete(Variable).where(Variable.id.in_(plan.retirable)))
            return plan

        monkeypatch.setattr(variable_sweep, "plan_retirement", plan_then_lose_the_race)

        retired = variable_sweep.retire_unused_variables(
            session, project_id=project_id, branch_id=None
        )

    assert retired == 0, "the count must come from the statements' rowcounts, not from the plan"
    # The row is gone all the same — this run simply is not the one that took it.
    with sync_session_factory() as session:
        assert session.get(Variable, fossil_id) is None


def test_scheduled_run_records_the_sweep_before_a_later_failure_can_hide_it(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """A run that dies after the delete must still say what it destroyed.

    In ``run_scan`` the sweep is the last work before the summary commit. In
    ``collect_metrics`` it sits at the HEAD of the run: the ``DELETE`` commits,
    then the reindex, every chunk's warehouse query under a 24h soft limit,
    anomaly recalculation and alert preparation all follow before
    ``result_summary`` is assembled. Anything raising in that span used to leave
    the deletions durable while ``variables_retired`` and the details sentence
    were never written — the job reported failure and said nothing at all about
    the rows it had removed.

    The reindex stands in for "anything after the delete" because it is the very
    next statement; the point is the ORDER, not which later stage fails.

    DISABLE-THE-FIX: delete the stub block that stamps ``job.result_summary``
    right after ``retire_unused_variables`` and the summary assertions go red
    while the variable stays deleted — the exact state this repairs.
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        config.scan_lookback_hours = 168
        session.commit()
        job = ScanJob(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            status=ScanJobStatus.pending.value,
            # Exactly what ``check_metrics_due`` stamps at creation.
            result_summary={"mode": "metrics_collection"},
        )
        session.add(job)
        session.commit()
        fossil = _seed_scan_created_variable(session, config, source_name="payload.user.adana")
        config_id = str(config.id)
        job_id = str(job.id)
        job_pk = job.id
        fossil_id = fossil.id

    def exploding_reindex(*args: object, **kwargs: object) -> None:
        raise RuntimeError("search cluster unreachable")

    set_adapter_factory(lambda ds: _sampling_warehouse())
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: object()
    )
    monkeypatch.setattr(
        metrics_catalog_sync,
        "generate_events",
        lambda *args, **kwargs: GenerationResult(columns_analyzed=1),
    )
    monkeypatch.setattr(metrics, "reindex_main_branch_from_worker", exploding_reindex)

    with pytest.raises(RuntimeError):
        metrics.collect_metrics.run(config_id, job_id)

    with sync_session_factory() as session:
        # The deletion is durable — it was committed by the sweep itself.
        assert session.get(Variable, fossil_id) is None
        failed = session.get(ScanJob, job_pk)
        assert failed is not None
        assert failed.status == ScanJobStatus.failed.value
        summary = failed.result_summary
        assert isinstance(summary, dict)
        # …and so is the record of it, on the failed row.
        assert summary["variables_retired"] == 1
        assert summary["details"] == ["Retired 1 unused variables no event refers to"]
        # The dispatcher's mode label is carried over, not clobbered: an
        # unlabelled failed row is indistinguishable from a failed manual scan,
        # which is why it is stamped at job creation in the first place.
        assert summary["mode"] == "metrics_collection"


def test_scheduled_run_defers_scalar_derived_variables_without_a_declared_lookback(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """A SCALAR column's variable waits for the operator to declare the window.

    On this path the catalog is ALWAYS windowed — the task returns early without
    a ``time_column`` — and with ``scan_lookback_hours`` unset
    ``resolve_lookback_window`` returns ``None`` and ``collect_metrics`` falls
    back to the collection window, which ``_resolve_collection_window`` sets to
    ``last_bucket - delta`` — three intervals in steady state on an hourly
    schedule. Cardinality judged over that slice can flip a column that is high
    over the table to
    ``is_low`` (``plan_column_meta``, non-JSON branch only), ``plan_events``
    then writes a LITERAL where the ``${token}`` stood, and the rewrite drops
    the field's contexts — the whole column at once, on every event carrying
    it. The evidence is lost at that rewrite, sweep or no sweep; what the sweep
    would add is the ROW, re-minted under a new id the next hour the column
    reads high again. That churn waits for a declared lookback.

    ``variables_retired`` is PRESENT and 0: the run swept — every JSON-derived
    variable was judged — and found nothing. Absent is reserved for a replay,
    which never asks the question (``test_replay_does_not_retire_variables``).

    DISABLE-THE-FIX: pass ``include_scalar_derived=True`` regardless of
    ``catalog_window_declared`` and the fossil is deleted and the count reads 1.
    (Loosening ``is_json_derived`` does NOT redden this one — ``campaign``'s
    FieldDefinition is ``string``, so no reading of the dotted-ness rule
    classifies it as JSON-derived. The dotted-ness rule is pinned in
    ``test_variable_retirement`` instead, where a JSON column exists to be
    matched.)
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        # The default, and the state of any config whose operator never typed a
        # lookback: nullable column, ``None`` in every request schema, blank in
        # the form.
        assert config.scan_lookback_hours is None
        fossil = _seed_scan_created_variable(
            session, config, source_name="campaign", column_type="string"
        )
        config_id = str(config.id)
        fossil_id = fossil.id

    set_adapter_factory(lambda ds: _sampling_warehouse())
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: object()
    )
    monkeypatch.setattr(
        metrics_catalog_sync,
        "generate_events",
        lambda *args, **kwargs: GenerationResult(columns_analyzed=1),
    )

    result = metrics.collect_metrics.run(config_id)

    assert result["mode"] == "metrics_collection"
    with sync_session_factory() as session:
        assert session.get(Variable, fossil_id) is not None
    assert result["variables_retired"] == 0
    # A run that retired nothing does not say "Retired 0" to the operator.
    assert not any("Retired" in line for line in result["details"])


def test_scheduled_run_sweeps_json_derived_variables_without_a_declared_lookback(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """A JSON key nothing refers to is recycled on every scheduled cycle.

    The ``is_low`` flip that keeps the scalar case waiting cannot reach a
    variable minted from a JSON column: a JSON column has no template and no
    literal fallback, its variables are the discovered paths and are always
    high. What a one-interval window does to one is drop a key absent this hour
    from the value rebuilt for that event — the "key that stopped arriving" the
    sweep exists for, one key on one event. Gating the whole call on the
    lookback left every one of production's 1929 JSON-derived variables
    unswept for the sake of the two that were not (measured 2026-09-03), and
    blank is the default.

    DISABLE-THE-FIX: revert ``collect_metrics`` to calling the sweep only under
    ``catalog_window_declared`` and the fossil survives with ``variables_retired``
    absent. Make ``_json_column_names`` return an empty set and it survives with
    the count reading 0.
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.scan_lookback_hours is None
        fossil = _seed_scan_created_variable(
            session, config, source_name="payload.user.adana", column_type="json"
        )
        config_id = str(config.id)
        fossil_id = fossil.id

    set_adapter_factory(lambda ds: _sampling_warehouse())
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: object()
    )
    monkeypatch.setattr(
        metrics_catalog_sync,
        "generate_events",
        lambda *args, **kwargs: GenerationResult(columns_analyzed=1),
    )

    result = metrics.collect_metrics.run(config_id)

    assert result["mode"] == "metrics_collection"
    assert result["variables_retired"] == 1
    with sync_session_factory() as session:
        assert session.get(Variable, fossil_id) is None
    assert "Retired 1 unused variables no event refers to" in result["details"]


def test_the_sweep_defers_scalar_derived_rows_and_says_how_many(
    sync_session_factory: sessionmaker[Session],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One call, both derivations: the JSON key goes, the column stays, and the
    log line says the column was left unjudged rather than found clean.

    ``deferred`` sits beside ``retired``/``planned``/``scanned`` because a line
    reporting a few retired keys would otherwise read as a full pass over the
    catalog. The default — what ``run_scan`` and the danger-zone endpoint mean
    — defers nothing, so the second call takes the row the first one left.

    DISABLE-THE-FIX: drop ``deferred`` from the log ``extra`` and the record
    has no such attribute; filter with ``include_scalar_derived`` inverted and
    the wrong row is deleted.
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        json_fossil = _seed_scan_created_variable(
            session, config, source_name="payload.user.adana", column_type="json"
        )
        scalar_fossil = _seed_scan_created_variable(
            session, config, source_name="campaign", column_type="string"
        )
        project_id = config.project_id
        json_fossil_id = json_fossil.id
        scalar_fossil_id = scalar_fossil.id

    with (
        caplog.at_level("INFO", logger="tripl.worker.variable_sweep"),
        sync_session_factory() as session,
    ):
        retired = variable_sweep.retire_unused_variables(
            session, project_id=project_id, branch_id=None, include_scalar_derived=False
        )

    assert retired == 1
    with sync_session_factory() as session:
        assert session.get(Variable, json_fossil_id) is None
        assert session.get(Variable, scalar_fossil_id) is not None

    records = [r for r in caplog.records if r.name == "tripl.worker.variable_sweep"]
    assert len(records) == 1
    record = records[0]
    assert (record.retired, record.planned, record.scanned, record.deferred) == (1, 1, 1, 1)

    # The project can defend scalar retirement only once every config declares
    # a representative window; another config's full-table run is insufficient.
    with sync_session_factory() as session:
        config = session.get(ScanConfig, config.id)
        assert config is not None
        config.scan_lookback_hours = 24
        session.commit()
        assert (
            variable_sweep.retire_unused_variables(session, project_id=project_id, branch_id=None)
            == 1
        )
        assert session.get(Variable, scalar_fossil_id) is None


def test_a_column_that_is_json_on_one_type_and_string_on_another_is_scalar(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A FieldDefinition is per event type, a variable is per branch.

    The same column name can be ``json`` on one type and ``string`` on another,
    and then the variable's token stands in a scalar column's stored value
    somewhere on the branch — the value a narrow window can flip to a literal.
    Conservatively scalar, so a scheduled run without a lookback leaves it.

    DISABLE-THE-FIX: in ``_json_column_names`` make a name JSON when ANY of its
    FieldDefinitions is (``or`` for ``and``) and the row is deleted.
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        fossil = _seed_scan_created_variable(
            session, config, source_name="payload.user.adana", column_type="json"
        )
        other_type = EventType(
            id=uuid.uuid4(),
            project_id=config.project_id,
            name="legacy",
            display_name="Legacy",
            description="",
        )
        session.add(other_type)
        session.flush()
        session.add(
            FieldDefinition(
                id=uuid.uuid4(),
                event_type_id=other_type.id,
                name="payload",
                display_name="payload",
                field_type="string",
                is_required=False,
                description="",
            )
        )
        session.commit()
        project_id = config.project_id
        fossil_id = fossil.id

    with sync_session_factory() as session:
        retired = variable_sweep.retire_unused_variables(
            session, project_id=project_id, branch_id=None, include_scalar_derived=False
        )

    assert retired == 0
    with sync_session_factory() as session:
        assert session.get(Variable, fossil_id) is not None


def test_scheduled_run_reindexes_whatever_the_sweep_deferred(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
) -> None:
    """The lookback narrows the sweep alone — the reindex has no such condition.

    Phase 1 syncs the catalog on every non-replay run whatever the window is, so
    the search index must be rebuilt on every non-replay run too. Only the
    DESTRUCTIVE half reads ``catalog_window_declared``, and even that only to
    decide how much it may take.

    DISABLE-THE-FIX: put the reindex under ``if catalog_window_declared:`` and
    ``reindexed`` stays empty.
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        assert config.scan_lookback_hours is None
        config_id = str(config.id)
        project_id = config.project_id

    reindexed: list[uuid.UUID] = []

    set_adapter_factory(lambda ds: _sampling_warehouse())
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: object()
    )
    monkeypatch.setattr(
        metrics_catalog_sync,
        "generate_events",
        lambda *args, **kwargs: GenerationResult(columns_analyzed=1),
    )
    monkeypatch.setattr(
        metrics,
        "reindex_main_branch_from_worker",
        lambda session, project_id_arg: reindexed.append(project_id_arg),
    )

    metrics.collect_metrics.run(config_id)

    assert reindexed == [project_id]
