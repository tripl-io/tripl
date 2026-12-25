"""A metrics replay reads its events from the live catalog.

The last manual scan contributes only how it named each column. Whatever was
added, archived or deleted since that scan has to show in the replayed series,
the coverage and the unplanned inbox.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.base import ColumnInfo
from tripl.models.coverage_metric import CoverageMetric
from tripl.models.event import Event
from tripl.models.event_metric import EventMetric
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.shadow_event_candidate import ShadowEventCandidate
from tripl.tests._replay_catalog import (
    _BUCKET,
    _LOW,
    _SCANNED_AT,
    _TEMPLATED,
    _USER_TEMPLATE,
    _Adapter,
    _add_event,
    _add_event_type,
    _add_job,
    _identity,
    _replay,
    _seed_config,
    _snapshot,
)
from tripl.worker.tasks.metrics.generation import _load_existing_generation_results

_LITERAL = {"event_name": _LOW, "user_id": _LOW}


@dataclass(frozen=True)
class _Case:
    snapshot: dict[str, dict[str, object]]
    scanned: list[tuple[str, str | None]]
    added: list[tuple[str, str | None]] = field(default_factory=list)
    # Warehouse row -> the catalog event it belongs to.
    rows: dict[tuple[str, str], tuple[str, str | None]] = field(default_factory=dict)


_CASES = {
    "event added under the same naming": _Case(
        snapshot=_TEMPLATED,
        scanned=[("Login", "${user_id}")],
        added=[("Signup", "${user_id}")],
        rows={
            ("Login", "u1"): ("Login", "${user_id}"),
            ("Signup", "u1"): ("Signup", "${user_id}"),
        },
    ),
    "column went from literal to templated": _Case(
        snapshot=_LITERAL,
        scanned=[("Login", "u1")],
        added=[("Login", "${user_id}")],
        rows={("Login", "u1"): ("Login", "u1"), ("Login", "u2"): ("Login", "${user_id}")},
    ),
    "column went from templated to literal": _Case(
        snapshot=_TEMPLATED,
        scanned=[("Login", "${user_id}")],
        added=[("Signup", "u7")],
        rows={("Login", "u1"): ("Login", "${user_id}"), ("Signup", "u7"): ("Signup", "u7")},
    ),
    "column joined the plan after the scan": _Case(
        snapshot={"event_name": _LOW},
        scanned=[("Login", None)],
        added=[("Signup", "${user_id}")],
        rows={("Login", "u1"): ("Login", None), ("Signup", "u1"): ("Signup", "${user_id}")},
    ),
    "scan template the catalog no longer holds": _Case(
        snapshot=_TEMPLATED,
        scanned=[("Login", "${user_id}")],
        added=[("Signup", "${other}")],
        rows={("Login", "u1"): ("Login", "${user_id}")},
    ),
}


@pytest.mark.parametrize("case", _CASES.values(), ids=_CASES.keys())
def test_replay_matches_every_event_the_catalog_holds(
    sync_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, case: _Case
) -> None:
    with sync_session_factory() as session:
        config, event_type = _seed_config(session, grouped=False)
        scanned = [_add_event(session, event_type, *spec) for spec in case.scanned]
        _add_job(
            session,
            config,
            {"generation_snapshot": _snapshot(event_type, case.snapshot, scanned)},
        )
        for spec in case.added:
            _add_event(session, event_type, *spec)
        session.commit()

    rows = [(_BUCKET, *row, 3) for row in case.rows]
    _replay(sync_session_factory, monkeypatch, config, _Adapter(["event_name", "user_id"], rows))

    with sync_session_factory() as session:
        counted = {
            name: count
            for name, count in session.execute(
                select(Event.source_name, EventMetric.count).join(
                    Event, Event.id == EventMetric.event_id
                )
            )
        }
        assert counted == {_identity(*spec): 3 for spec in case.rows.values()}
        assert session.scalars(select(ShadowEventCandidate)).all() == []
        coverage = session.scalars(select(CoverageMetric)).one()
        assert coverage.matched_count == coverage.total_count == 3 * len(rows)


class _BreakdownAdapter(_Adapter):
    """Also answers the breakdown statement, with ``user_id`` as the broken-down column."""

    def get_time_bucketed_breakdown_counts_multi(
        self, *args: object, **kwargs: object
    ) -> tuple[list[str], list[str], list[tuple[object, ...]]]:
        return (
            self._columns,
            [],
            [
                (bucket, "user_id", user, False, name, user, n)
                for bucket, name, user, n in self._rows
            ],
        )


@pytest.mark.parametrize("case", _CASES.values(), ids=_CASES.keys())
def test_replay_breakdowns_match_the_same_events_as_the_totals(
    sync_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, case: _Case
) -> None:
    with sync_session_factory() as session:
        config, event_type = _seed_config(session, grouped=False)
        config.metric_breakdown_columns = ["user_id"]
        scanned = [_add_event(session, event_type, *spec) for spec in case.scanned]
        _add_job(
            session,
            config,
            {"generation_snapshot": _snapshot(event_type, case.snapshot, scanned)},
        )
        for spec in case.added:
            _add_event(session, event_type, *spec)
        session.commit()

    rows = [(_BUCKET, *row, 3) for row in case.rows]
    adapter = _BreakdownAdapter(["event_name", "user_id"], rows)
    _replay(sync_session_factory, monkeypatch, config, adapter)

    with sync_session_factory() as session:
        stored = session.execute(
            select(Event.source_name, EventMetricBreakdown.breakdown_value).join(
                Event, Event.id == EventMetricBreakdown.event_id
            )
        )
        assert {(name, value) for name, value in stored} == {
            (_identity(*spec), user) for (_name, user), spec in case.rows.items()
        }


def test_replay_collects_a_group_the_last_scan_never_saw(
    sync_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    with sync_session_factory() as session:
        config, page_view = _seed_config(session, grouped=True)
        login = _add_event(session, page_view, "Login", "${user_id}")
        _add_job(
            session,
            config,
            {"generation_snapshot": _snapshot(page_view, _TEMPLATED, [login], grouped=True)},
        )
        purchase = _add_event_type(session, config.project_id, "purchase")
        paid = _add_event(session, purchase, "Paid", "${user_id}")
        session.commit()

    _replay(
        sync_session_factory,
        monkeypatch,
        config,
        _Adapter(
            ["event_name", "user_id", "kind"],
            [(_BUCKET, "Login", "u1", "pv", 3), (_BUCKET, "Paid", "u1", "purchase", 5)],
        ),
    )

    with sync_session_factory() as session:
        stored = session.scalars(select(EventMetric)).all()
        assert {m.event_id: m.count for m in stored if m.event_id} == {login.id: 3, paid.id: 5}
        assert {m.event_type_id: m.count for m in stored if m.event_type_id} == {
            page_view.id: 3,
            purchase.id: 5,
        }
        assert session.scalars(select(ShadowEventCandidate)).all() == []


@pytest.mark.parametrize("gone", ["archived", "deleted", "replaced"])
def test_replay_follows_what_happened_to_a_scanned_event(
    sync_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, gone: str
) -> None:
    """A snapshot never makes a retired event collect, nor names a missing row."""
    with sync_session_factory() as session:
        config, event_type = _seed_config(session, grouped=False)
        login = _add_event(session, event_type, "Login", "${user_id}")
        _add_job(
            session,
            config,
            {"generation_snapshot": _snapshot(event_type, _TEMPLATED, [login])},
        )
        successor: Event | None = None
        if gone == "archived":
            login.status = "archived"
        else:
            session.delete(login)
            session.flush()
        if gone == "replaced":
            successor = _add_event(session, event_type, "Login", "${user_id}")
        session.commit()

    _replay(
        sync_session_factory,
        monkeypatch,
        config,
        _Adapter(["event_name", "user_id"], [(_BUCKET, "Login", "u1", 3)]),
    )

    with sync_session_factory() as session:
        event_ids = set(
            session.scalars(select(EventMetric.event_id).where(EventMetric.event_id.is_not(None)))
        )
        assert event_ids == ({successor.id} if successor else set())
        # Only a deleted event is unplanned; an archived one was put away.
        unplanned = session.scalars(select(ShadowEventCandidate.event_name)).all()
        assert unplanned == ([_identity("Login", "${user_id}")] if gone == "deleted" else [])


def test_the_scan_naming_survives_later_jobs_and_unreadable_snapshots(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Collections store no snapshot and a newer format is skipped, not trusted.

    More of them than the lookup reads at once, so the filter is what finds the
    scan and not the walk over the rows it returned.
    """
    with sync_session_factory() as session:
        config, event_type = _seed_config(session, grouped=False)
        _add_job(session, config, {"generation_snapshot": _snapshot(event_type, _TEMPLATED, [])})
        for hours in range(1, 7):
            _add_job(
                session,
                config,
                {"mode": "metrics_collection"},
                completed_at=_SCANNED_AT + timedelta(hours=hours),
            )
        _add_job(
            session,
            config,
            {"generation_snapshot": {"version": 2}},
            completed_at=_SCANNED_AT + timedelta(hours=7),
        )

        _groups, single_result = _load_existing_generation_results(
            session,
            config=config,
            columns=[ColumnInfo("event_name", "String"), ColumnInfo("user_id", "String")],
        )

        assert single_result is not None
        assert single_result.col_meta["user_id"] == _USER_TEMPLATE


def test_columns_without_a_snapshot_are_named_in_the_order_the_scan_uses(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The default name puts JSON columns after the regular ones."""
    with sync_session_factory() as session:
        config, _event_type = _seed_config(session, grouped=False)
        _groups, single_result = _load_existing_generation_results(
            session,
            config=config,
            columns=[ColumnInfo("event_name", "JSON"), ColumnInfo("user_id", "String")],
        )

        assert single_result is not None
        assert list(single_result.col_meta) == ["user_id", "event_name"]
