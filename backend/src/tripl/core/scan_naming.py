"""How a scan names its events: by one Event type, or by the values of one column.

A config can carry both fields when an Event type is chosen after a column; the
chosen Event type always wins so manual runs, dry runs, scheduled collections,
replays, and SQL previews agree.

The column stays reserved even when an Event type is chosen:
``reserved_catalog_columns`` and the generators' ``event_type_column=`` take
``config.event_type_column``, not ``scan_group_column()``, so it never becomes a
catalogued field. An event name format may still read it.
"""

from __future__ import annotations

from collections.abc import Mapping

from tripl.models.scan_config import ScanConfig


def scan_group_column(config: ScanConfig) -> str | None:
    """The column whose values name this scan's event types, or None.

    Returns None when an Event type is chosen (it names every row) or when
    neither naming field is set.
    """
    if config.event_type_id is not None:
        return None
    return config.event_type_column or None


def group_column_index(config: ScanConfig, reg_index: Mapping[str, int]) -> int | None:
    """Where the naming column sits in a metric row, or None when the scan does not group."""
    column = scan_group_column(config)
    return reg_index.get(column) if column is not None else None
