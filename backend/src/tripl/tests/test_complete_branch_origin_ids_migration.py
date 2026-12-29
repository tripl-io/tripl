"""Migration tests for backfilling branch ``origin_id``s and dropping ``origin_ids_complete``.

Every test runs on SQLite, and on PostgreSQL in the ``pg_concurrency`` CI job.
"""

from __future__ import annotations

import importlib.util
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

from tripl.services.plan.plan_branch_landing import plan_merge
from tripl.tests._pg_url import _engine_or_skip

_MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "alembic"
    / "versions"
    / "a2c4e6f8b0d1_complete_branch_origin_ids.py"
)

_metadata = sa.MetaData()

_plan_revisions = sa.Table(
    "plan_revisions",
    _metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("project_id", sa.Uuid(), nullable=False),
    sa.Column("payload", sa.JSON(), nullable=False),
)
_plan_branches = sa.Table(
    "plan_branches",
    _metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("project_id", sa.Uuid(), nullable=False),
    sa.Column("name", sa.String(255), nullable=False),
    # Enums, as in production: PostgreSQL refuses to compare or set them as text.
    sa.Column("kind", sa.Enum("main", "working", name="plan_branch_kind"), nullable=False),
    sa.Column(
        "status",
        sa.Enum(
            "draft", "ready_for_review", "approved", "merged", "closed", name="plan_branch_status"
        ),
        nullable=False,
    ),
    sa.Column("base_revision_id", sa.Uuid(), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("origin_ids_complete", sa.Boolean(), nullable=False, server_default=sa.false()),
)
_approvals = sa.Table(
    "plan_branch_approvals",
    _metadata,
    sa.Column("branch_id", sa.Uuid(), nullable=False),
    sa.Column("plan_hash", sa.String(64), nullable=True),
)
_event_types = sa.Table(
    "event_types",
    _metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("project_id", sa.Uuid(), nullable=False),
    sa.Column("branch_id", sa.Uuid(), nullable=False),
    sa.Column("name", sa.String(100), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)
_field_definitions = sa.Table(
    "field_definitions",
    _metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("event_type_id", sa.Uuid(), nullable=False),
    sa.Column("name", sa.String(100), nullable=False),
)
_events = sa.Table(
    "events",
    _metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("project_id", sa.Uuid(), nullable=False),
    sa.Column("branch_id", sa.Uuid(), nullable=False),
    sa.Column("event_type_id", sa.Uuid(), nullable=False),
    sa.Column("name", sa.String(500), nullable=False),
    sa.Column("origin_id", sa.Uuid(), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("source_name", sa.String(500), nullable=True),
    sa.Column("title", sa.String(500), nullable=False, server_default=""),
    sa.Column("description", sa.Text(), nullable=False, server_default=""),
    sa.Column(
        "status", sa.Enum("draft", "live", name="event_status"), nullable=False, default="draft"
    ),
    sa.Column("order", sa.Integer(), nullable=False, server_default="0"),
)
_field_values = sa.Table(
    "event_field_values",
    _metadata,
    sa.Column("event_id", sa.Uuid(), nullable=False),
    sa.Column("field_definition_id", sa.Uuid(), nullable=False),
    sa.Column("value", sa.Text(), nullable=False),
)
_meta_fields = sa.Table(
    "meta_field_definitions",
    _metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("name", sa.String(100), nullable=False),
)
_meta_values = sa.Table(
    "event_meta_values",
    _metadata,
    sa.Column("event_id", sa.Uuid(), nullable=False),
    sa.Column("meta_field_definition_id", sa.Uuid(), nullable=False),
    sa.Column("value", sa.Text(), nullable=False),
)
_tags = sa.Table(
    "event_tags",
    _metadata,
    sa.Column("event_id", sa.Uuid(), nullable=False),
    sa.Column("name", sa.String(100), nullable=False),
)
_relations = sa.Table(
    "event_type_relations",
    _metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("project_id", sa.Uuid(), nullable=False),
    sa.Column("branch_id", sa.Uuid(), nullable=False),
    sa.Column("source_event_type_id", sa.Uuid(), nullable=False),
    sa.Column("target_event_type_id", sa.Uuid(), nullable=False),
    sa.Column("source_field_id", sa.Uuid(), nullable=False),
    sa.Column("target_field_id", sa.Uuid(), nullable=False),
    sa.Column("origin_id", sa.Uuid(), nullable=True),
    sa.Column("relation_type", sa.String(50), nullable=False, server_default="belongs_to"),
    sa.Column("description", sa.Text(), nullable=False, server_default=""),
)

_T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
_T1 = _T0 + timedelta(hours=1)
_T2 = _T0 + timedelta(hours=2)


def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("_complete_branch_origin_ids", _MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(params=["sqlite", pytest.param("pg", marks=pytest.mark.pg_concurrency)])
def conn(request: pytest.FixtureRequest) -> Iterator[sa.Connection]:
    on_pg = request.param == "pg"
    engine = _engine_or_skip() if on_pg else sa.create_engine("sqlite://")
    with engine.connect() as connection, connection.begin() as transaction:
        if on_pg:
            # A schema of its own, gone with the rollback.
            schema = f"origins_{uuid.uuid4().hex}"
            connection.execute(sa.text(f"CREATE SCHEMA {schema}"))
            connection.execute(sa.text(f"SET LOCAL search_path TO {schema}"))
        _metadata.create_all(connection)
        yield connection
        transaction.rollback()
    engine.dispose()


def _upgrade(conn: sa.Connection) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        _migration().upgrade()


def _downgrade(conn: sa.Connection) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        _migration().downgrade()


def _add_branch(
    conn: sa.Connection,
    project_id: uuid.UUID,
    *,
    name: str,
    kind: str = "working",
    status: str = "draft",
    base_revision_id: uuid.UUID | None = None,
    created_at: datetime = _T1,
    origin_ids_complete: bool = False,
) -> uuid.UUID:
    branch_id = uuid.uuid4()
    conn.execute(
        _plan_branches.insert(),
        {
            "id": branch_id,
            "project_id": project_id,
            "name": name,
            "kind": kind,
            "status": status,
            "base_revision_id": base_revision_id,
            "created_at": created_at,
            "origin_ids_complete": origin_ids_complete,
        },
    )
    return branch_id


def _add_revision(conn: sa.Connection, project_id: uuid.UUID, payload: dict[str, Any]) -> uuid.UUID:
    rev_id = uuid.uuid4()
    conn.execute(
        _plan_revisions.insert(),
        {"id": rev_id, "project_id": project_id, "payload": payload},
    )
    return rev_id


def _add_event_type(
    conn: sa.Connection,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    name: str,
    *,
    created_at: datetime = _T0,
) -> uuid.UUID:
    et_id = uuid.uuid4()
    conn.execute(
        _event_types.insert(),
        {
            "id": et_id,
            "project_id": project_id,
            "branch_id": branch_id,
            "name": name,
            "created_at": created_at,
        },
    )
    return et_id


def _add_field(conn: sa.Connection, event_type_id: uuid.UUID, name: str) -> uuid.UUID:
    fd_id = uuid.uuid4()
    conn.execute(
        _field_definitions.insert(),
        {"id": fd_id, "event_type_id": event_type_id, "name": name},
    )
    return fd_id


def _add_event(
    conn: sa.Connection,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    event_type_id: uuid.UUID,
    name: str,
    *,
    origin_id: uuid.UUID | None = None,
    created_at: datetime = _T0,
    **columns: Any,
) -> uuid.UUID:
    ev_id = uuid.uuid4()
    conn.execute(
        _events.insert(),
        {
            "id": ev_id,
            "project_id": project_id,
            "branch_id": branch_id,
            "event_type_id": event_type_id,
            "name": name,
            "origin_id": origin_id,
            "created_at": created_at,
            **columns,
        },
    )
    return ev_id


def _add_relation(
    conn: sa.Connection,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    source_et: uuid.UUID,
    source_field: uuid.UUID,
    target_et: uuid.UUID,
    target_field: uuid.UUID,
    *,
    origin_id: uuid.UUID | None = None,
    **columns: Any,
) -> uuid.UUID:
    rel_id = uuid.uuid4()
    conn.execute(
        _relations.insert(),
        {
            "id": rel_id,
            "project_id": project_id,
            "branch_id": branch_id,
            "source_event_type_id": source_et,
            "target_event_type_id": target_et,
            "source_field_id": source_field,
            "target_field_id": target_field,
            "origin_id": origin_id,
            **columns,
        },
    )
    return rel_id


def _event_origin(conn: sa.Connection, event_id: uuid.UUID) -> uuid.UUID | None:
    return conn.scalar(sa.select(_events.c.origin_id).where(_events.c.id == event_id))


def _relation_origin(conn: sa.Connection, rel_id: uuid.UUID) -> uuid.UUID | None:
    return conn.scalar(sa.select(_relations.c.origin_id).where(_relations.c.id == rel_id))


def _snapshot(conn: sa.Connection, branch_id: uuid.UUID) -> dict[str, Any]:
    """The branch as a plan snapshot records it, in the parts a merge pairs."""
    types = {
        row.id: row.name
        for row in conn.execute(
            sa.select(_event_types).where(_event_types.c.branch_id == branch_id)
        )
    }
    fields = {row.id: row.name for row in conn.execute(sa.select(_field_definitions))}

    def origin(row: Any) -> dict[str, str]:
        return {"origin_id": str(row["origin_id"])} if row["origin_id"] else {}

    events = []
    for row in conn.execute(sa.select(_events).where(_events.c.branch_id == branch_id)).mappings():
        values = conn.execute(sa.select(_field_values).where(_field_values.c.event_id == row["id"]))
        events.append(
            {
                "id": str(row["id"]),
                "event_type_name": types[row["event_type_id"]],
                **{
                    name: row[name]
                    for name in ("name", "source_name", "title", "description", "status", "order")
                },
                "field_values": [
                    {"field_name": fields[value.field_definition_id], "value": value.value}
                    for value in values
                ],
                "meta_values": [],
                "tags": [],
                **origin(row),
            }
        )
    relations = [
        {
            "id": str(row["id"]),
            "source_event_type_name": types[row["source_event_type_id"]],
            "source_field_name": fields[row["source_field_id"]],
            "target_event_type_name": types[row["target_event_type_id"]],
            "target_field_name": fields[row["target_field_id"]],
            "relation_type": row["relation_type"],
            "description": row["description"],
            **origin(row),
        }
        for row in conn.execute(
            sa.select(_relations).where(_relations.c.branch_id == branch_id)
        ).mappings()
    ]
    return {"snapshot_version": 2, "events": events, "relations": relations}


class _Plan:
    """Main and one branch opened from it, of events under one type ``track``."""

    def __init__(self, conn: sa.Connection, *events: dict[str, Any]) -> None:
        self.conn = conn
        self.project_id = uuid.uuid4()
        self.main_id = _add_branch(conn, self.project_id, name="main", kind="main", status="merged")
        self.types = {self.main_id: _add_event_type(conn, self.project_id, self.main_id, "track")}
        self.main = [self.add(self.main_id, **event) for event in events]

    def add(self, branch_id: uuid.UUID, name: str = "dup", **columns: Any) -> uuid.UUID:
        return _add_event(
            self.conn, self.project_id, branch_id, self.types[branch_id], name, **columns
        )

    def open(self, *events: dict[str, Any], status: str = "draft") -> list[uuid.UUID]:
        """Take main as the base and open a branch that holds ``events``."""
        self.base = _snapshot(self.conn, self.main_id)
        self.branch_id = _add_branch(
            self.conn,
            self.project_id,
            name="legacy",
            status=status,
            base_revision_id=_add_revision(self.conn, self.project_id, self.base),
        )
        self.conn.execute(_approvals.insert(), {"branch_id": self.branch_id, "plan_hash": "h"})
        self.types[self.branch_id] = _add_event_type(
            self.conn, self.project_id, self.branch_id, "track", created_at=_T1
        )
        return [self.add(self.branch_id, **{"created_at": _T1, **event}) for event in events]

    def origins(self, events: list[uuid.UUID]) -> list[uuid.UUID | None]:
        return [_event_origin(self.conn, event) for event in events]

    def merge(self) -> list[tuple[str, str]]:
        """What the merge would do to main's events: each op and the row it writes."""
        landing = plan_merge(
            self.base, _snapshot(self.conn, self.main_id), _snapshot(self.conn, self.branch_id)
        )
        return [(op.kind, op.branch["id"] if op.branch else "") for op in landing.ops]

    def review(self) -> tuple[str, str | None]:
        status = self.conn.scalar(
            sa.select(_plan_branches.c.status).where(_plan_branches.c.id == self.branch_id)
        )
        approval = self.conn.scalar(
            sa.select(_approvals.c.plan_hash).where(_approvals.c.branch_id == self.branch_id)
        )
        return str(status), approval


def test_untouched_namesakes_link_by_content_and_merge_nothing(conn: sa.Connection) -> None:
    rows = [{"description": "a"}, {"description": "b"}, {"description": "b"}]
    plan = _Plan(conn, *rows)
    copies = plan.open(*reversed(rows), status="approved")

    _upgrade(conn)

    origins = plan.origins(copies)
    assert origins[2] == plan.main[0]
    assert set(origins) == set(plan.main)
    assert plan.merge() == []
    assert plan.review() == ("approved", "h")


def test_an_edited_namesake_links_by_field_values_then_by_position(conn: sa.Connection) -> None:
    plan = _Plan(conn, {"order": 1}, {"order": 2}, {"order": 3}, {"order": 4})
    main_field = _add_field(conn, plan.types[plan.main_id], "kind")
    for event_id, value in zip(plan.main, ("x", "y", "z", "z"), strict=True):
        conn.execute(
            _field_values.insert(),
            {"event_id": event_id, "field_definition_id": main_field, "value": value},
        )
    copies = plan.open(
        {"order": 4, "title": "t"}, {"order": 3, "title": "t"}, {"order": 9}, {"order": 2}
    )
    branch_field = _add_field(conn, plan.types[plan.branch_id], "kind")
    for event_id, value in zip(copies, ("z", "z", "x", "edited"), strict=True):
        conn.execute(
            _field_values.insert(),
            {"event_id": event_id, "field_definition_id": branch_field, "value": value},
        )

    _upgrade(conn)

    first, second, third, fourth = plan.main
    assert plan.origins(copies) == [fourth, third, first, second]


def test_a_namesake_added_on_the_branch_leaves_the_copy_linked(conn: sa.Connection) -> None:
    plan = _Plan(conn, {"description": "same"})
    added, copy = plan.open(
        {"description": "same", "created_at": _T2}, {"description": "edited on the branch"}
    )

    _upgrade(conn)

    assert plan.origins([copy, added]) == [plan.main[0], None]
    assert plan.merge() == [("write", str(plan.main[0])), ("create", "")]


def test_a_deleted_namesake_costs_main_one_row_a_log_line_and_the_approval(
    conn: sa.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    plan = _Plan(conn, {"description": "kept"}, {"description": "deleted"})
    copies = plan.open({"description": "kept"}, status="approved")

    with caplog.at_level("WARNING", logger="alembic.runtime.migration"):
        _upgrade(conn)

    kept, deleted = plan.main
    assert plan.origins(copies) == [kept]
    assert plan.merge() == [("delete", str(deleted))]
    assert plan.review() == ("ready_for_review", None)
    [message] = [record.getMessage() for record in caplog.records]
    assert str(plan.branch_id) in message
    assert "track / dup" in message
    assert message.endswith(str(deleted))


def test_a_merged_branch_keeps_its_status_and_logs_nothing(
    conn: sa.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    plan = _Plan(conn, {"description": "a"}, {"description": "b"})
    copies = plan.open({"description": "a"}, status="merged")

    with caplog.at_level("WARNING", logger="alembic.runtime.migration"):
        _upgrade(conn)

    assert plan.origins(copies) == [plan.main[0]]
    assert plan.review() == ("merged", "h")
    assert caplog.records == []


@pytest.mark.parametrize("change", ["renamed", "deleted"])
def test_a_namesake_main_changed_since_links_by_the_bases_name(
    conn: sa.Connection, change: str
) -> None:
    plan = _Plan(conn, {"description": "a"}, {"description": "b"})
    copies = plan.open({"description": "a"}, {"description": "b"})
    where = _events.c.id == plan.main[0]
    if change == "renamed":
        conn.execute(sa.update(_events).where(where).values(name="old"))
    else:
        conn.execute(sa.delete(_events).where(where))

    _upgrade(conn)

    assert plan.origins(copies) == plan.main
    assert plan.merge() == []


def test_a_name_main_moved_to_another_row_does_not_mislead(conn: sa.Connection) -> None:
    plan = _Plan(conn, {"name": "a"}, {"name": "b"})
    copies = plan.open({"name": "a"}, {"name": "b"})
    for event_id, name in zip(plan.main, ("x", "a"), strict=True):
        conn.execute(sa.update(_events).where(_events.c.id == event_id).values(name=name))

    _upgrade(conn)

    assert plan.origins(copies) == plan.main
    assert plan.merge() == []


def test_the_scan_identity_links_before_the_name(conn: sa.Connection) -> None:
    plan = _Plan(conn, {"name": "a", "source_name": "S1"}, {"name": "b", "source_name": "S2"})
    copies = plan.open({"name": "b", "source_name": "S1"}, {"name": "a", "source_name": "S2"})

    _upgrade(conn)

    assert plan.origins(copies) == plan.main


def test_a_base_that_records_no_ids_reads_mains_rows(conn: sa.Connection) -> None:
    plan = _Plan(conn, {"name": "a"})
    [copy] = plan.open({"name": "a"})
    conn.execute(
        sa.update(_plan_revisions).values(
            payload={"events": [{"event_type_name": "track", "name": "a"}], "relations": None}
        )
    )

    _upgrade(conn)

    assert plan.origins([copy]) == plan.main


def test_events_unique_claimed_late_and_renamed(conn: sa.Connection) -> None:
    project_id = uuid.uuid4()
    main_id = _add_branch(
        conn, project_id, name="main", kind="main", status="merged", origin_ids_complete=False
    )
    main_track = _add_event_type(conn, project_id, main_id, "track")

    m_unique = _add_event(conn, project_id, main_id, main_track, "checkout")
    m_claimed = _add_event(conn, project_id, main_id, main_track, "claimed")
    m_late = _add_event(conn, project_id, main_id, main_track, "added_after_base", created_at=_T2)
    _add_event(conn, project_id, main_id, main_track, "original_name")

    base = _snapshot(conn, main_id)
    base["events"] = [event for event in base["events"] if event["id"] != str(m_late)]
    base_rev = _add_revision(conn, project_id, base)

    branch_id = _add_branch(
        conn, project_id, name="legacy", base_revision_id=base_rev, origin_ids_complete=False
    )
    branch_track = _add_event_type(conn, project_id, branch_id, "track")

    b_unique = _add_event(conn, project_id, branch_id, branch_track, "checkout")
    b_holder = _add_event(
        conn, project_id, branch_id, branch_track, "claimed_renamed", origin_id=m_claimed
    )
    b_claim_clash = _add_event(conn, project_id, branch_id, branch_track, "claimed")
    b_late = _add_event(conn, project_id, branch_id, branch_track, "added_after_base")
    b_renamed = _add_event(conn, project_id, branch_id, branch_track, "renamed_on_branch")

    # A branch that already has complete origins is untouched even if a row is unplaced.
    complete_id = _add_branch(
        conn, project_id, name="complete", base_revision_id=base_rev, origin_ids_complete=True
    )
    complete_track = _add_event_type(conn, project_id, complete_id, "track")
    c_new = _add_event(conn, project_id, complete_id, complete_track, "checkout")

    _upgrade(conn)

    assert _event_origin(conn, b_unique) == m_unique
    assert _event_origin(conn, b_holder) == m_claimed
    assert _event_origin(conn, b_claim_clash) is None
    assert _event_origin(conn, b_late) is None
    assert _event_origin(conn, b_renamed) is None
    assert _event_origin(conn, c_new) is None
    assert _event_origin(conn, m_unique) is None
    assert _event_origin(conn, m_late) is None

    columns = {col["name"] for col in sa.inspect(conn).get_columns("plan_branches")}
    assert "origin_ids_complete" not in columns


def test_no_base_revision_uses_created_at_cutoff(conn: sa.Connection) -> None:
    project_id = uuid.uuid4()
    main_id = _add_branch(conn, project_id, name="main", kind="main", status="merged")
    m_old_et = _add_event_type(conn, project_id, main_id, "track", created_at=_T0)
    m_old_fd = _add_field(conn, m_old_et, "user_id")
    m_new_et = _add_event_type(conn, project_id, main_id, "late_type", created_at=_T2)
    m_new_fd = _add_field(conn, m_new_et, "id")

    m_old_ev = _add_event(conn, project_id, main_id, m_old_et, "old_ev", created_at=_T0)
    _add_event(conn, project_id, main_id, m_old_et, "late_ev", created_at=_T2)
    m_old_rel = _add_relation(conn, project_id, main_id, m_old_et, m_old_fd, m_old_et, m_old_fd)
    m_late_rel = _add_relation(conn, project_id, main_id, m_old_et, m_old_fd, m_new_et, m_new_fd)

    branch_id = _add_branch(
        conn,
        project_id,
        name="no-base",
        base_revision_id=None,
        created_at=_T1,
        origin_ids_complete=False,
    )
    b_old_et = _add_event_type(conn, project_id, branch_id, "track", created_at=_T1)
    b_old_fd = _add_field(conn, b_old_et, "user_id")
    b_new_et = _add_event_type(conn, project_id, branch_id, "late_type", created_at=_T1)
    b_new_fd = _add_field(conn, b_new_et, "id")

    b_old_ev = _add_event(conn, project_id, branch_id, b_old_et, "old_ev", created_at=_T1)
    b_late_ev = _add_event(conn, project_id, branch_id, b_old_et, "late_ev", created_at=_T1)
    b_old_rel = _add_relation(conn, project_id, branch_id, b_old_et, b_old_fd, b_old_et, b_old_fd)
    b_late_rel = _add_relation(conn, project_id, branch_id, b_old_et, b_old_fd, b_new_et, b_new_fd)

    _upgrade(conn)

    assert _event_origin(conn, b_old_ev) == m_old_ev
    assert _event_origin(conn, b_late_ev) is None
    assert _relation_origin(conn, b_old_rel) == m_old_rel
    assert _relation_origin(conn, b_late_rel) is None
    assert _relation_origin(conn, m_late_rel) is None


def test_merged_and_closed_branches_are_also_filled(conn: sa.Connection) -> None:
    project_id = uuid.uuid4()
    main_id = _add_branch(conn, project_id, name="main", kind="main", status="merged")
    m_et = _add_event_type(conn, project_id, main_id, "track")
    m_ev = _add_event(conn, project_id, main_id, m_et, "purchase")
    base_rev = _add_revision(conn, project_id, _snapshot(conn, main_id))

    merged_id = _add_branch(
        conn,
        project_id,
        name="was-merged",
        status="merged",
        base_revision_id=base_rev,
        origin_ids_complete=False,
    )
    closed_id = _add_branch(
        conn,
        project_id,
        name="was-closed",
        status="closed",
        base_revision_id=base_rev,
        origin_ids_complete=False,
    )
    merged_et = _add_event_type(conn, project_id, merged_id, "track")
    closed_et = _add_event_type(conn, project_id, closed_id, "track")
    merged_ev = _add_event(conn, project_id, merged_id, merged_et, "purchase")
    closed_ev = _add_event(conn, project_id, closed_id, closed_et, "purchase")

    _upgrade(conn)

    assert _event_origin(conn, merged_ev) == m_ev
    assert _event_origin(conn, closed_ev) == m_ev


def test_relations_unique_namesakes_claimed_and_late(conn: sa.Connection) -> None:
    project_id = uuid.uuid4()
    main_id = _add_branch(conn, project_id, name="main", kind="main", status="merged")
    m_src = _add_event_type(conn, project_id, main_id, "track")
    m_tgt = _add_event_type(conn, project_id, main_id, "screen")
    m_f_unique = _add_field(conn, m_src, "unique_id")
    m_f_bdup = _add_field(conn, m_src, "bdup_id")
    m_f_mdup = _add_field(conn, m_src, "mdup_id")
    m_f_claimed = _add_field(conn, m_src, "claimed_id")
    m_f_late = _add_field(conn, m_src, "late_id")
    m_tgt_id = _add_field(conn, m_tgt, "id")

    mr_unique = _add_relation(conn, project_id, main_id, m_src, m_f_unique, m_tgt, m_tgt_id)
    mr_bdup = _add_relation(conn, project_id, main_id, m_src, m_f_bdup, m_tgt, m_tgt_id)
    _add_relation(conn, project_id, main_id, m_src, m_f_mdup, m_tgt, m_tgt_id)
    mr_mdup_2 = _add_relation(
        conn, project_id, main_id, m_src, m_f_mdup, m_tgt, m_tgt_id, description="second"
    )
    mr_claimed = _add_relation(conn, project_id, main_id, m_src, m_f_claimed, m_tgt, m_tgt_id)
    mr_late = _add_relation(conn, project_id, main_id, m_src, m_f_late, m_tgt, m_tgt_id)

    base = _snapshot(conn, main_id)
    base["relations"] = [item for item in base["relations"] if item["id"] != str(mr_late)]
    base_rev = _add_revision(conn, project_id, base)

    branch_id = _add_branch(
        conn, project_id, name="rels", base_revision_id=base_rev, origin_ids_complete=False
    )
    b_src = _add_event_type(conn, project_id, branch_id, "track")
    b_tgt = _add_event_type(conn, project_id, branch_id, "screen")
    b_f_unique = _add_field(conn, b_src, "unique_id")
    b_f_bdup = _add_field(conn, b_src, "bdup_id")
    b_f_mdup = _add_field(conn, b_src, "mdup_id")
    b_f_claimed = _add_field(conn, b_src, "claimed_id")
    b_f_other = _add_field(conn, b_src, "other_id")
    b_f_late = _add_field(conn, b_src, "late_id")
    b_tgt_id = _add_field(conn, b_tgt, "id")

    br_unique = _add_relation(conn, project_id, branch_id, b_src, b_f_unique, b_tgt, b_tgt_id)
    br_bdup_1 = _add_relation(conn, project_id, branch_id, b_src, b_f_bdup, b_tgt, b_tgt_id)
    br_bdup_2 = _add_relation(conn, project_id, branch_id, b_src, b_f_bdup, b_tgt, b_tgt_id)
    br_mdup = _add_relation(
        conn, project_id, branch_id, b_src, b_f_mdup, b_tgt, b_tgt_id, description="second"
    )
    br_holder = _add_relation(
        conn, project_id, branch_id, b_src, b_f_other, b_tgt, b_tgt_id, origin_id=mr_claimed
    )
    br_claim_clash = _add_relation(conn, project_id, branch_id, b_src, b_f_claimed, b_tgt, b_tgt_id)
    br_late = _add_relation(conn, project_id, branch_id, b_src, b_f_late, b_tgt, b_tgt_id)

    _upgrade(conn)

    assert _relation_origin(conn, br_unique) == mr_unique
    assert {_relation_origin(conn, br_bdup_1), _relation_origin(conn, br_bdup_2)} == {mr_bdup, None}
    assert _relation_origin(conn, br_mdup) == mr_mdup_2
    assert _relation_origin(conn, br_holder) == mr_claimed
    assert _relation_origin(conn, br_claim_clash) is None
    assert _relation_origin(conn, br_late) is None
    assert _relation_origin(conn, mr_late) is None


def test_second_project_is_untouched_and_isolated(conn: sa.Connection) -> None:
    p1, p2 = uuid.uuid4(), uuid.uuid4()
    m1 = _add_branch(conn, p1, name="main", kind="main", status="merged")
    m2 = _add_branch(conn, p2, name="main", kind="main", status="merged")
    m1_ev = _add_event(conn, p1, m1, _add_event_type(conn, p1, m1, "track"), "login")
    _add_event(conn, p2, m2, _add_event_type(conn, p2, m2, "track"), "login")
    rev1 = _add_revision(conn, p1, _snapshot(conn, m1))
    rev2 = _add_revision(conn, p2, _snapshot(conn, m2))

    b1 = _add_branch(conn, p1, name="b1", base_revision_id=rev1, origin_ids_complete=False)
    b2 = _add_branch(conn, p2, name="b2", base_revision_id=rev2, origin_ids_complete=True)
    b1_ev = _add_event(conn, p1, b1, _add_event_type(conn, p1, b1, "track"), "login")
    b2_ev = _add_event(conn, p2, b2, _add_event_type(conn, p2, b2, "track"), "login")

    _upgrade(conn)

    assert _event_origin(conn, b1_ev) == m1_ev
    assert _event_origin(conn, b2_ev) is None


def test_upgrade_downgrade_upgrade_is_idempotent(conn: sa.Connection) -> None:
    project_id = uuid.uuid4()
    main_id = _add_branch(conn, project_id, name="main", kind="main", status="merged")
    m_et = _add_event_type(conn, project_id, main_id, "track")
    m_ev_1 = _add_event(conn, project_id, main_id, m_et, "first")
    _add_event(conn, project_id, main_id, m_et, "second")
    base_rev = _add_revision(conn, project_id, _snapshot(conn, main_id))

    branch_id = _add_branch(
        conn, project_id, name="feat", base_revision_id=base_rev, origin_ids_complete=False
    )
    b_et = _add_event_type(conn, project_id, branch_id, "track")
    b_ev_1 = _add_event(conn, project_id, branch_id, b_et, "first")

    _upgrade(conn)
    assert _event_origin(conn, b_ev_1) == m_ev_1

    _downgrade(conn)
    flags = dict(
        conn.execute(sa.select(_plan_branches.c.id, _plan_branches.c.origin_ids_complete)).all()
    )
    assert flags == {main_id: True, branch_id: True}
    assert _event_origin(conn, b_ev_1) == m_ev_1

    # A new unplaced row added after downgrade stays NULL on re-upgrade because
    # downgrade marks all branches complete.
    b_ev_2 = _add_event(conn, project_id, branch_id, b_et, "second")
    _upgrade(conn)

    assert _event_origin(conn, b_ev_1) == m_ev_1
    assert _event_origin(conn, b_ev_2) is None
    columns = {col["name"] for col in sa.inspect(conn).get_columns("plan_branches")}
    assert "origin_ids_complete" not in columns
