from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterable, Mapping
from datetime import datetime

#: How many property entries (``<json_column>.<path>``) one scan config may list
#: in ``metric_breakdown_columns``, and separately in ``distribution_drift_fields``.
#: A scalar breakdown reads a column the scan already groups on; a property one
#: parses the JSON document on every row of the window, once per property, so
#: their number is what bounds the extra cost of one collection query.
MAX_PROPERTY_FIELDS = 10

# One segment of a property path, and the column in front of it: the grammar
# every adapter's JSON path helper already enforces before it interpolates a
# segment into SQL. Checked at the save boundary too, so a path no warehouse
# would accept is refused while the user is still choosing it.
_PROPERTY_SEGMENT_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")


def normalize_json_value_paths(paths: Iterable[str] | None) -> list[str]:
    if not paths:
        return []

    normalized: list[str] = []
    seen: set[str] = set()
    for raw_path in paths:
        path = raw_path.strip()
        if not path or "." not in path:
            continue
        if path in seen:
            continue
        seen.add(path)
        normalized.append(path)
    return sorted(normalized)


def group_json_value_paths(paths: Iterable[str] | None) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for full_path in normalize_json_value_paths(paths):
        column_name, json_path = full_path.split(".", 1)
        grouped.setdefault(column_name, []).append(json_path)
    return grouped


def set_nested_value(target: dict[str, object], dotted_path: str, value: object) -> None:
    parts = [part for part in dotted_path.split(".") if part]
    if not parts:
        return

    cursor = target
    for part in parts[:-1]:
        next_value = cursor.get(part)
        if not isinstance(next_value, dict):
            next_value = {}
            cursor[part] = next_value
        cursor = next_value
    cursor[parts[-1]] = value


def decode_json_path_value(raw_value: object) -> object:
    if raw_value is None or isinstance(raw_value, (bool, int, float, list, dict)):
        return raw_value
    if isinstance(raw_value, str):
        try:
            return json.loads(raw_value)
        except json.JSONDecodeError:
            return raw_value
    return str(raw_value)


def json_safe(value: object) -> object:
    """Recursively convert warehouse driver values into JSON-native types.

    ``json.dumps(..., default=str)`` is not enough: ``default`` is never applied to
    dict keys, so a driver ``Map(Date, String)`` still raises ``TypeError``.
    Keys become ``str``, which also lets ``sort_keys=True`` order keys of mixed types.
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, datetime):
        # Match preview isoformat for datetimes; ``str()`` separates date and time with a space.
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    return str(value)


def format_json_path_value(raw_value: object) -> str:
    value = decode_json_path_value(raw_value)
    if value is None:
        return "null"
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)
    # Only a list or dict reaches here. Its leaves are raw driver values, so run ``json_safe``.
    # Do not change this rendering, including key order: event names are built from it,
    # so existing events would get a new identity. Drift also compares stored samples.
    # For the same reason a scalar datetime keeps ``str()`` while a nested one uses isoformat.
    return json.dumps(json_safe(value), ensure_ascii=False, sort_keys=True)


def object_property_paths(
    paths: Iterable[str],
    *,
    pinned: Collection[str] = (),
    documented: Collection[str] = (),
) -> dict[str, str]:
    """Map each leaf path to its enclosing object property path (column-relative).

    Omitted leaves stay standalone. The shallowest prefix folds if it has child
    paths, is not itself a leaf, and has no ``pinned`` path at or below it.
    ``documented`` leaves act as pins; ``documented`` objects are exact fold points.
    """
    leaves = sorted(set(paths))
    leaf_set = set(leaves)
    documented_set = set(documented)
    pins = set(pinned) | (documented_set & leaf_set)
    fold_points = documented_set - leaf_set
    roots: dict[str, str] = {}

    def pinned_at_or_below(prefix: str) -> bool:
        below = prefix + "."
        return any(pin == prefix or pin.startswith(below) for pin in pins)

    def fold(prefix: str, members: list[str]) -> None:
        # ``members`` are the leaves strictly below ``prefix`` (every leaf of the
        # column when ``prefix`` is empty), grouped here by their next segment.
        depth = prefix.count(".") + 1 if prefix else 0
        children: dict[str, list[str]] = {}
        for leaf in members:
            segment = leaf.split(".")[depth]
            child = f"{prefix}.{segment}" if prefix else segment
            if leaf != child:
                children.setdefault(child, []).append(leaf)
        for child, below in children.items():
            if child in leaf_set:
                continue
            can_fold = not pinned_at_or_below(child)
            deeper_fold_point = any(point.startswith(child + ".") for point in fold_points)
            if can_fold and (child in fold_points or not deeper_fold_point):
                for leaf in below:
                    roots[leaf] = child
                continue
            fold(child, below)

    fold("", [leaf for leaf in leaves if leaf])
    return roots


def build_json_value(
    column_name: str,
    paths: Iterable[str],
    *,
    preserved_values: dict[str, object] | None = None,
    property_paths: Mapping[str, str] | None = None,
) -> str:
    """Build the JSON template replacing paths with ``${column.path}`` tokens.

    ``property_paths`` folds nested object leaves into one object token
    (``{"user": "${props.user}"}``). Entries in ``preserved_values`` are never
    folded.
    """
    json_obj: dict[str, object] = {}
    preserved_values = preserved_values or {}
    property_paths = property_paths or {}

    for path in sorted(paths):
        full_path = f"{column_name}.{path}"
        if full_path in preserved_values:
            set_nested_value(json_obj, path, preserved_values[full_path])
            continue
        path = property_paths.get(path, path)
        set_nested_value(json_obj, path, f"${{{column_name}.{path}}}")

    return json.dumps(json_obj, ensure_ascii=False, sort_keys=True)


def flatten_json_paths(
    value: object, *, prefix: str = "", include_objects: bool = False
) -> list[tuple[str, object]]:
    """Return ``(dotted path, value)`` for every leaf of ``value``.

    When ``include_objects`` is true, also emit each non-empty nested dict at
    its own path before its leaves for object-property sampling.
    """
    if isinstance(value, dict):
        flattened: list[tuple[str, object]] = []
        if include_objects and prefix and value:
            flattened.append((prefix, value))
        for key, nested_value in value.items():
            next_prefix = f"{prefix}.{key}" if prefix else str(key)
            flattened.extend(
                flatten_json_paths(
                    nested_value, prefix=next_prefix, include_objects=include_objects
                )
            )
        return flattened
    if not prefix:
        return []
    return [(prefix, value)]


def split_property_field(entry: str) -> tuple[str, str] | None:
    """Split ``<json_column>.<path>`` into ``(column, path)``, or ``None`` for scalars.

    Raises ``ValueError`` if any segment is empty or not an identifier so no
    unvalidated segment is interpolated into warehouse SQL.
    """
    if "." not in entry:
        return None
    column, path = entry.split(".", 1)
    segments = [column, *path.split(".")]
    if not all(_PROPERTY_SEGMENT_RE.match(segment) for segment in segments):
        msg = (
            f"Invalid property path {entry!r}: use <json_column>.<path>, where every "
            "segment is letters, digits and underscores and does not start with a digit"
        )
        raise ValueError(msg)
    return column, path


def is_property_field(entry: str) -> bool:
    return "." in entry


def extract_json_path(raw_value: object, path: str) -> object:
    """The value at dotted ``path`` of a JSON document, or ``None`` if it has none.

    The row-by-row counterpart of the adapters' SQL extraction, for the Python
    fallbacks: the document may arrive decoded or as JSON text.
    """
    value = decode_json_path_value(raw_value)
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def json_scalar_text(value: object) -> str | None:
    """A JSON value as the text SQL extraction yields: ``None`` for JSON null.

    Strings are unquoted and booleans are ``true``/``false`` (``->>`` and
    ``JSON_VALUE`` agree on both); containers are JSON text.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(json_safe(value), ensure_ascii=False, sort_keys=True)
