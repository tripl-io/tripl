"""Driver-free Trino SQL helpers shared by Trino and Athena adapters.

Loads ``trino.dbapi`` lazily via :func:`import_trino`.

Values are rendered as quoted literals (:func:`quote_literal`) instead of bound
parameters: Trino's DB-API client formats ``?`` parameters as ``'...'`` literals
into ``EXECUTE ... USING`` (requiring positional ordering and an extra round
trip), and Athena's ``ExecutionParameters`` also take literal SQL text. Trino
string literals have no escape sequences, so doubling ``'`` is complete.
"""

from __future__ import annotations

from datetime import datetime
from types import ModuleType

from tripl.core.bucketing import to_utc

_TS_LITERAL_FMT = "%Y-%m-%d %H:%M:%S.%f"
_DATE_LITERAL_FMT = "%Y-%m-%d"


def quote_ident(name: str) -> str:
    """A double-quoted Trino identifier; a double quote inside is doubled."""
    return '"' + name.replace('"', '""') + '"'


def quote_literal(value: object) -> str:
    """A Trino ``varchar`` literal holding ``str(value)``.

    Trino string literals have no escape sequences: the quote is doubled and
    nothing else is special, so this is the whole of the escaping (see the
    module docstring for why values are not bound instead).
    """
    return "'" + str(value).replace("'", "''") + "'"


def utc_timestamp_tz_literal(value: datetime) -> str:
    """A UTC instant as ``timestamp(6) with time zone`` at UTC."""
    return f"TIMESTAMP '{to_utc(value).strftime(_TS_LITERAL_FMT)} UTC'"


def utc_timestamp_literal(value: datetime) -> str:
    """A UTC instant as a zone-less ``timestamp(6)`` holding its UTC wall clock."""
    return f"TIMESTAMP '{to_utc(value).strftime(_TS_LITERAL_FMT)}'"


def utc_date_literal(value: datetime) -> str:
    return f"DATE '{to_utc(value).strftime(_DATE_LITERAL_FMT)}'"


def import_trino() -> ModuleType:
    """``trino.dbapi``, imported on first use."""
    import trino.dbapi

    return trino.dbapi


# --------------------------------------------------------------------------- #
# column types
# --------------------------------------------------------------------------- #


def _norm(type_name: str) -> str:
    return type_name.strip().lower()


def is_zoned_type(type_name: str) -> bool:
    """``timestamp(p) with time zone``: an instant carrying its zone."""
    name = _norm(type_name)
    return name.startswith("timestamp") and name.endswith("with time zone")


def is_text_type(type_name: str) -> bool:
    name = _norm(type_name)
    return name.startswith(("varchar", "char"))


def is_float_type(type_name: str) -> bool:
    return _norm(type_name) in ("double", "real")


def is_container_type(type_name: str) -> bool:
    """``array(...)``, ``map(...)`` and ``row(...)``: values with no ``varchar`` cast."""
    return _norm(type_name).startswith(("array", "map", "row"))


def is_json_type(type_name: str) -> bool:
    return _norm(type_name) == "json"
