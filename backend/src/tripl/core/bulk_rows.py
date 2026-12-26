"""Batched upserts and deletes for the tables a collection run rewrites.

One statement shape serves PostgreSQL and the SQLite test database: the conflict
target is always the column list, which both dialects resolve to the unique key.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, delete, tuple_
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import InstrumentedAttribute, Session
from sqlalchemy.sql.base import ReadOnlyColumnCollection
from sqlalchemy.sql.elements import KeyedColumnElement

from tripl.core.id_chunks import chunked

# PostgreSQL/psycopg caps a single statement at 65535 bind parameters, and
# SQLite (the dev and test database) at 32766. A multi-row INSERT contributes
# one parameter per column per row and a tuple ``IN`` one per element per key,
# so both are split to stay under the lower ceiling, with a margin.
MAX_BIND_PARAMS = 32000

type Excluded = ReadOnlyColumnCollection[str, KeyedColumnElement[Any]]


def upsert(
    session: Session,
    model: type[Any],
    rows: Sequence[dict[str, Any]],
    *,
    keys: Sequence[str],
    update: Sequence[str] | Callable[[Excluded], dict[str, Any]],
    index_where: ColumnElement[bool] | None = None,
    executemany: bool = False,
) -> None:
    """Insert ``rows``, or refresh the stored row holding the same ``keys``.

    ``update`` names the columns that take the incoming value, or builds the
    assignments from the incoming row. ``index_where`` selects a partial unique
    index over ``keys``.

    ``executemany`` runs one single-row statement over each batch instead of one
    multi-row VALUES: it compiles once rather than building a bind parameter per
    cell, which on a replay's breakdown rows cost several times the database's
    own work.
    """
    if not rows:
        return
    is_sqlite = session.bind is not None and session.bind.dialect.name == "sqlite"
    insert = sqlite_insert if is_sqlite else postgresql_insert
    for chunk in chunked(list(rows), max(1, MAX_BIND_PARAMS // len(rows[0]))):
        stmt = insert(model) if executemany else insert(model).values(chunk)
        assignments = (
            update(stmt.excluded)
            if callable(update)
            else {column: stmt.excluded[column] for column in update}
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=list(keys), index_where=index_where, set_=assignments
        )
        if executemany:
            session.execute(stmt, chunk)
        else:
            session.execute(stmt)


def delete_window(
    session: Session,
    model: type[Any],
    time_from: datetime,
    time_to: datetime,
    *where: ColumnElement[bool],
) -> int:
    """Delete the matching rows whose bucket is in ``[time_from, time_to)``; return the count."""
    result = session.execute(
        delete(model).where(model.bucket >= time_from, model.bucket < time_to, *where)
    )
    return int(getattr(result, "rowcount", 0) or 0)


def delete_keys(
    session: Session,
    model: type[Any],
    columns: Sequence[InstrumentedAttribute[Any]],
    keys: Sequence[tuple[object, ...]],
    *where: ColumnElement[bool],
) -> int:
    """Delete the matching rows whose ``columns`` equal one of ``keys``; return the count.

    A NULL key element matches nothing, as in any row-value ``IN``. Each ``where``
    clause may carry at most one bind parameter.
    """
    deleted = 0
    for batch in chunked(keys, (MAX_BIND_PARAMS - len(where)) // len(columns)):
        result = session.execute(delete(model).where(*where, tuple_(*columns).in_(batch)))
        deleted += int(getattr(result, "rowcount", 0) or 0)
    return deleted
