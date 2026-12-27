"""Scan columns that are metric dimensions or identity, not tracked event fields.

Lives here rather than in ``worker.tasks.metrics.tasks`` because the scan task
needs it too, and importing the metrics task module for one pure helper would
couple two task entry points for no reason.
"""

from __future__ import annotations

from collections.abc import Mapping

from tripl.core.analyzers.event_plan import name_format_base_columns
from tripl.json_paths import normalize_json_value_paths
from tripl.models.scan_config import ScanConfig


def _event_group_rule_columns(config: ScanConfig) -> set[str]:
    """Return columns matched by the scan's event group rules.

    Unless they are reserved, catalog sync creates a field for the column and
    grouped events show the rule's pattern as its value.
    Reads ``event_group_rules`` defensively because it is stored as freeform JSON.
    """
    # Use declared ``json_value_paths``, not dots, to distinguish JSON paths from
    # columns: ClickHouse ``Nested`` columns like ``params.key`` contain dots.
    json_value_paths = frozenset(normalize_json_value_paths(config.json_value_paths))
    columns: set[str] = set()
    for rule in config.event_group_rules or ():
        if not isinstance(rule, Mapping):
            continue
        conditions = rule.get("conditions")
        if not isinstance(conditions, list):
            continue
        for condition in conditions:
            if not isinstance(condition, Mapping):
                continue
            # Accept only strings: coercing ``None`` with ``str()`` would
            # reserve a literal column named ``"None"``.
            field = condition.get("field")
            if not isinstance(field, str):
                continue
            name = field.strip()
            if not name:
                continue
            if name in json_value_paths:
                # Drop declared JSON paths whole without reducing to the base
                # column: reserving the base column removes its FieldDefinition
                # and drops every JSON-path variable under it.
                continue
            # Pass every other field through verbatim, dotted or not, without
            # inventing base names. Missing a real dotted column creates a
            # spurious FieldDefinition, while an extra name only appears in the
            # dry-run reserved list.
            columns.add(name)
    return columns


def reserved_catalog_columns(config: ScanConfig) -> set[str]:
    """Return metric-dimension and identity columns that must not become event fields.

    Subtract the ``event_name_format`` columns, and JSON base columns, last: without a
    FieldDefinition a placeholder has no value and the whole scan fails. Do not use this
    set in ``check_scalar_columns_unreserved``: it would reject group-rule breakdowns.
    """
    reserved = (
        config.event_type_column,
        config.time_column,
        config.app_version_column,
        config.platform_column,
    )
    named = {column for column in reserved if column} | _event_group_rule_columns(config)
    return named - name_format_base_columns(config.event_name_format)
