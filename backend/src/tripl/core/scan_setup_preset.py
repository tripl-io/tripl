"""One-step "event + properties" scan setup preset.

Maps ``event_name_column`` and ``properties_column`` onto the standard
single-event-type scan fields (``event_name_format`` is ``event_name_column`` in braces, no
``event_type_column``, no ``json_value_paths``, no ``event_group_rules``) so
all scan, collection, replay, and dry-run paths run unchanged.
``worker.utils.scan_preset`` narrows projected columns and ensures both fields
exist on the event type. Pure: imported by schemas, services, and worker.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Literal

from tripl.core.name_template import format_keys

ScanSetupPreset = Literal["custom", "event_properties"]

SETUP_PRESET_CUSTOM: ScanSetupPreset = "custom"
SETUP_PRESET_EVENT_PROPERTIES: ScanSetupPreset = "event_properties"

# The event type a preset scan files its events under when none was chosen.
# An event type is a folder, and the preset has one folder's worth of events.
PRESET_EVENT_TYPE_NAME = "Events"


def preset_event_name_format(event_name_column: str) -> str:
    """The name format that names each event by its event column alone."""
    return "{" + event_name_column + "}"


def is_event_properties_preset(setup_preset: str | None) -> bool:
    return setup_preset == SETUP_PRESET_EVENT_PROPERTIES


def apply_setup_preset(
    fields: Mapping[str, object],
    *,
    explicit: Collection[str],
) -> dict[str, object]:
    """Validate preset fields and return the derived scan config overrides.

    ``fields`` is the merged config; ``explicit`` names the keys sent in this write.
    A derived field such as ``json_value_paths`` conflicts only if sent, else it is overwritten.
    With the preset on, missing, equal or already used preset columns always raise ``ValueError``.
    """
    preset = fields.get("setup_preset") or SETUP_PRESET_CUSTOM
    event_column = _column(fields.get("event_name_column"))
    properties_column = _column(fields.get("properties_column"))

    if not is_event_properties_preset(str(preset)):
        for key in ("event_name_column", "properties_column"):
            if key in explicit and fields.get(key):
                raise ValueError(f"{key} is only used by the event_properties setup preset")
        return {"event_name_column": None, "properties_column": None}

    if event_column is None:
        raise ValueError("the event_properties setup preset needs event_name_column")
    if properties_column is None:
        raise ValueError("the event_properties setup preset needs properties_column")
    if event_column == properties_column:
        raise ValueError("event_name_column and properties_column must be different columns")
    for role in ("time_column", "app_version_column", "platform_column"):
        if fields.get(role) in (event_column, properties_column):
            raise ValueError(f"event_name_column and properties_column cannot also be the {role}")

    name_format = preset_event_name_format(event_column)
    # The format grammar ends a key at the first ``}``; a column it cannot
    # spell cannot name an event.
    if format_keys(name_format) != [event_column]:
        raise ValueError("event_name_column cannot be used in an event name format")

    if "event_type_column" in explicit and fields.get("event_type_column"):
        raise ValueError(
            "the event_properties setup preset names events from event_name_column; "
            "event_type_column must be empty"
        )
    if "event_name_format" in explicit and fields.get("event_name_format") not in (
        None,
        "",
        name_format,
    ):
        raise ValueError(
            "the event_properties setup preset derives event_name_format from event_name_column"
        )
    if "json_value_paths" in explicit and fields.get("json_value_paths"):
        raise ValueError(
            "the event_properties setup preset catalogues every key of the properties column; "
            "json_value_paths must be empty"
        )
    if "event_group_rules" in explicit and fields.get("event_group_rules"):
        raise ValueError(
            "the event_properties setup preset does not use event group rules; "
            "switch to the custom setup to merge event names"
        )

    return {
        "event_name_column": event_column,
        "properties_column": properties_column,
        "event_type_column": None,
        "event_name_format": name_format,
        "json_value_paths": [],
        "event_group_rules": [],
    }


def _column(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None
