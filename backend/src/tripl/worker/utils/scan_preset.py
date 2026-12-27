"""Runtime helpers for the event-plus-properties setup preset.

``core.scan_setup_preset`` maps the preset onto ordinary config fields. Once
the warehouse returns columns, this module drops unconfigured ``SELECT *``
columns so extra keys do not blow up ``GROUP BY`` row caps, verifies the
properties column is JSON, and ensures the event type has fields for both
columns. Shared by ``tasks.scan``, ``tasks.metrics``, and ``tasks.scan_dry_run``.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from tripl.core.adapters.base import ColumnInfo
from tripl.core.analyzers.cardinality import _is_json_type
from tripl.core.errors import CollectionError
from tripl.core.json_string_columns import JSON_STRING_ENGINE_NAMES
from tripl.core.scan_setup_preset import PRESET_EVENT_TYPE_NAME, is_event_properties_preset
from tripl.core.warehouse_types import is_string_type
from tripl.models.event_type import EventType
from tripl.models.scan_config import ScanConfig
from tripl.worker.utils.event_types import ensure_event_type_with_fields
from tripl.worker.utils.reserved_columns import reserved_catalog_columns


def preset_column_problem(config: ScanConfig, columns: list[ColumnInfo]) -> str | None:
    """Why the preset's two columns cannot be scanned as configured, or None.

    Worded for a person: ``preset_scan_columns`` raises it as a ``CollectionError``,
    which ``user_facing_error`` shows verbatim. It fails a dry run as it fails a run.
    """
    if not is_event_properties_preset(config.setup_preset):
        return None
    by_name = {column.name: column for column in columns}
    event_column = config.event_name_column
    properties_column = config.properties_column
    for role, name in (("event", event_column), ("properties", properties_column)):
        if not name or name not in by_name:
            return (
                f"Scan failed: the {role} column {name!r} is not in the base query's "
                "columns. Select it in the query, or pick another column."
            )
    assert properties_column is not None
    column = by_name[properties_column]
    # String columns opted into ``json_string_columns`` are already typed as
    # JSON by ``core.json_string_columns``; anything reaching this check is
    # unparsed text.
    if not _is_json_type(column.type_name):
        hint = (
            f" or tick 'Parse as JSON' for it ({JSON_STRING_ENGINE_NAMES})"
            if is_string_type(column.type_name)
            else ""
        )
        return (
            f"Scan failed: the properties column {properties_column!r} is "
            f"{column.type_name}, not a JSON column, so its keys cannot be read. "
            f"Pick a JSON, Map or struct column{hint}."
        )
    return None


def preset_scan_columns(config: ScanConfig, columns: list[ColumnInfo]) -> list[ColumnInfo]:
    """The columns a run reads: all of them, or the preset's own.

    ``columns`` has the time column removed already, as every caller does.
    Raises ``CollectionError`` when the preset's columns are missing or the properties
    column is not JSON.
    """
    if not is_event_properties_preset(config.setup_preset):
        return columns
    problem = preset_column_problem(config, columns)
    if problem is not None:
        raise CollectionError(problem)
    kept = {
        config.event_name_column,
        config.properties_column,
        config.app_version_column,
        config.platform_column,
        *(config.metric_breakdown_columns or ()),
        *(config.distribution_drift_fields or ()),
    }
    # Reserved columns are what other settings name (group rules included);
    # the time column is not in ``columns`` by now.
    kept |= reserved_catalog_columns(config)
    return [column for column in columns if column.name in kept]


def ensure_preset_event_type(
    session: Session, config: ScanConfig, columns: list[ColumnInfo]
) -> EventType:
    """The preset's event type, with a field for the event and properties columns.

    The API files a preset config under an event type when it is saved; this
    covers the one it chose having been deleted since (the FK nulls the id), and
    re-points the config at the recreated one so replay finds it too.
    """
    name = PRESET_EVENT_TYPE_NAME
    if config.event_type_id is not None:
        current = session.get(EventType, config.event_type_id)
        if current is not None:
            name = current.name
    wanted = {config.event_name_column, config.properties_column}
    event_type = ensure_event_type_with_fields(
        session,
        config.project_id,
        name,
        [column for column in columns if column.name in wanted],
        set(),
    )
    if config.event_type_id != event_type.id:
        config.event_type_id = event_type.id
    return event_type
