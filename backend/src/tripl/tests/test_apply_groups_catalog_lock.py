"""Applying group rules waits for the other catalog writers of its project."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from tripl.core.analyzers import _event_generator_merge
from tripl.core.analyzers._event_generator_lock import lock_project_catalog
from tripl.core.analyzers._event_generator_merge import merge_existing_events_for_group_rules
from tripl.tests._pg_url import _engine_or_skip

_RULES = [
    {
        "name": "Clicks",
        "condition_logic": "all",
        "conditions": [{"field": "action", "pattern": "^click$"}],
    }
]


@pytest.mark.parametrize("event_types", [0, 1, 3])
def test_the_lock_comes_before_the_first_catalog_read(
    monkeypatch: pytest.MonkeyPatch, sync_engine: Engine, sync_session: Session, event_types: int
) -> None:
    project_id = uuid.uuid4()
    steps: list[object] = []

    def _lock(_session: Session, locked: uuid.UUID) -> None:
        steps.append(locked)

    @event.listens_for(sync_engine, "before_cursor_execute")
    def _record(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        steps.append(statement)

    monkeypatch.setattr(_event_generator_merge, "lock_project_catalog", _lock)
    merge_existing_events_for_group_rules(
        sync_session,
        project_id=project_id,
        event_type_ids=[uuid.uuid4() for _ in range(event_types)],
        event_group_rules=_RULES,
    )

    assert steps[0] == project_id
    assert steps.count(project_id) == 1
    assert len(steps) > 1


@pytest.mark.postgres
def test_applying_groups_waits_while_a_scan_holds_the_catalog() -> None:
    engine = _engine_or_skip()
    project_id = uuid.uuid4()
    try:
        with Session(engine) as scan, Session(engine) as apply:
            lock_project_catalog(scan, project_id)
            apply.execute(text("SET LOCAL lock_timeout = '200ms'"))
            with pytest.raises(OperationalError) as refused:
                merge_existing_events_for_group_rules(
                    apply,
                    project_id=project_id,
                    event_type_ids=[uuid.uuid4()],
                    event_group_rules=_RULES,
                )
            # lock_not_available: the wait on the scan's lock timed out.
            assert getattr(refused.value.orig, "sqlstate", None) == "55P03"
    finally:
        engine.dispose()
