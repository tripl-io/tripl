"""Golden snapshots of what one worker run wrote: every table, normalised.

Not a test module. ``snapshot`` reads the whole database, ``written`` keeps the
rows a run added or removed, ``check_golden`` compares them with a file under
``golden/``. Ids become the name of the row they point at, clock columns the
database fills are dropped, and empty columns and columns still at their literal
default, the model's or else the server's, are left out, so a new column with
such a default does not touch the files.

``TRIPL_WRITE_GOLDEN=1`` writes the file and fails the test: read the new values
before running it again without the variable.
"""

from __future__ import annotations

import json
import os
import re
import sys
import uuid
from collections import Counter
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, date, datetime, tzinfo
from difflib import unified_diff
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Column, ColumnElement, DefaultClause, TextClause, select
from sqlalchemy.orm import Session

from tripl.models import Base

_GOLDEN_DIR = Path(__file__).parent / "golden"
_UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
_NAME_COLUMNS = ("name", "source_name", "type")

type Snapshot = dict[str, dict[uuid.UUID, dict[str, Any]]]


@contextmanager
def frozen_clock(instant: datetime) -> Iterator[None]:
    """Make ``datetime.now`` answer ``instant`` in every loaded ``tripl`` module."""

    class _FrozenType(type):
        def __instancecheck__(cls, value: object) -> bool:
            return isinstance(value, datetime)

    class _Frozen(datetime, metaclass=_FrozenType):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:  # type: ignore[override]
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    def reading_the_wall_clock() -> list[Any]:
        return [
            module
            for name, module in list(sys.modules.items())
            if name.startswith("tripl.")
            and not name.startswith("tripl.tests.")
            and getattr(module, "datetime", None) is datetime
        ]

    with pytest.MonkeyPatch.context() as patch:
        for module in reading_the_wall_clock():
            patch.setattr(module, "datetime", _Frozen)
        yield
        late = [module.__name__ for module in reading_the_wall_clock()]
    assert not late, f"import these before freezing the clock: {late}"


def snapshot(session: Session) -> Snapshot:
    """Every row of every table, by primary key, without the database-clock columns."""
    session.rollback()
    tables: Snapshot = {}
    for table in Base.metadata.sorted_tables:
        columns = [column for column in table.columns if not _filled_by_the_database_clock(column)]
        for row in session.execute(select(*columns)).mappings():
            values = {
                column.name: row[column] for column in columns if not _is_unset(column, row[column])
            }
            key = values.pop("id", None) or uuid.uuid4()
            tables.setdefault(table.name, {})[key] = values
    return tables


def written(before: Snapshot, after: Snapshot) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """The rows ``after`` has and ``before`` has not, and the reverse, per table.

    A row deleted and written back unchanged is not a difference; the same row
    written twice is one.
    """
    names = {
        key: _label(table, values)
        for tables in (before, after)
        for table, rows in tables.items()
        for key, values in rows.items()
    }

    def rendered(tables: Snapshot, table: str) -> Counter[str]:
        return Counter(
            json.dumps(normalise(values, names), sort_keys=True, ensure_ascii=False)
            for values in tables.get(table, {}).values()
        )

    changes: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for table in sorted(before.keys() | after.keys()):
        old, new = rendered(before, table), rendered(after, table)
        change = {
            side: [json.loads(row) for row in sorted(rows.elements())]
            for side, rows in (("removed", old - new), ("added", new - old))
            if rows
        }
        if change:
            changes[table] = change
    return changes


def normalise(value: Any, names: Mapping[uuid.UUID, str]) -> Any:
    """``value`` as JSON that is the same on every machine: named ids, rounded floats."""
    if isinstance(value, uuid.UUID):
        return names.get(value, "<unknown id>")
    if isinstance(value, str):
        return _UUID.sub(lambda match: names.get(uuid.UUID(match[0]), "<unknown id>"), value)
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, datetime):
        moment = value.astimezone(UTC) if value.tzinfo else value
        return moment.replace(tzinfo=None).isoformat(timespec="minutes")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(normalise(k, names)): normalise(v, names) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalise(item, names) for item in value]
    return value


def check_golden(name: str, actual: Mapping[str, Any]) -> None:
    """Compare ``actual`` with ``golden/<name>.json``."""
    path = _golden_file(name)
    rendered = _one_row_per_line(actual) + "\n"
    if os.environ.get("TRIPL_WRITE_GOLDEN"):
        path.parent.mkdir(exist_ok=True)
        path.write_text(rendered, encoding="utf-8")
        pytest.fail(f"wrote {path.name}: review it, then run without TRIPL_WRITE_GOLDEN")
    # Compared as lines: pytest's own diff of two nested dicts this size takes minutes.
    expected = path.read_text(encoding="utf-8")
    if rendered != expected:
        diff = unified_diff(
            expected.splitlines(), rendered.splitlines(), path.name, "this run", n=0, lineterm=""
        )
        pytest.fail("\n".join(diff), pytrace=False)


def load_golden(name: str) -> dict[str, Any]:
    golden: dict[str, Any] = json.loads(_golden_file(name).read_text(encoding="utf-8"))
    return golden


def _golden_file(name: str) -> Path:
    return _GOLDEN_DIR / f"{name}.json"


def _filled_by_the_database_clock(column: Column[Any]) -> bool:
    return column.server_default is not None and "now()" in str(
        getattr(column.server_default, "arg", "")
    )


def _is_unset(column: Column[Any], value: object) -> bool:
    if value is None or value in ("", [], {}):
        return True
    if column.default is not None:
        return column.default.is_scalar and value == column.default.arg
    return isinstance(column.server_default, DefaultClause) and _is_literal(
        column.server_default.arg, value
    )


def _is_literal(default: str | ColumnElement[Any] | TextClause, value: object) -> bool:
    """Whether ``value`` is what the DDL literal ``default`` stores."""
    literal = default if isinstance(default, str) else str(default).strip("'")
    if isinstance(value, str):
        return value == literal
    try:
        return bool(value == json.loads(literal))
    except ValueError:
        return False


def _label(table: str, values: Mapping[str, Any]) -> str:
    name = next((values[column] for column in _NAME_COLUMNS if column in values), None)
    return f"<{table}>" if name is None else f"<{table} {name}>"


def _one_row_per_line(value: Any, indent: str = "") -> str:
    inner = f"{indent}  "
    if (
        isinstance(value, dict)
        and value
        and any(isinstance(v, (dict, list)) for v in value.values())
    ):
        items = [
            f"{inner}{json.dumps(key)}: {_one_row_per_line(value[key], inner)}"
            for key in sorted(value)
        ]
        return "{\n" + ",\n".join(items) + f"\n{indent}}}"
    if isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
        items = [f"{inner}{json.dumps(item, sort_keys=True, ensure_ascii=False)}" for item in value]
        return "[\n" + ",\n".join(items) + f"\n{indent}]"
    return json.dumps(value, sort_keys=True, ensure_ascii=False)
