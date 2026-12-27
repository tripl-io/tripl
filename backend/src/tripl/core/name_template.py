"""Shared ``{key}`` and ``${variable}`` template grammars for event naming.

Single definition shared by the scan pipeline, replay path, API event naming,
and variable retirement so all callers extract the same placeholders and
hand-created events match scan-generated identities.
"""

from __future__ import annotations

import json
import re
from typing import Any

from tripl.json_paths import format_json_path_value

NAME_FORMAT_PATTERN = re.compile(r"\{([^}]+)\}")

# ``${variable}`` references inside stored catalog field values (distinct from
# ``NAME_FORMAT_PATTERN``, which names warehouse columns at scan time).
# Allows empty ``${}`` so malformed tokens are visible and fail to resolve
# rather than being missed by ``core.variable_retirement``.
VARIABLE_TOKEN_PATTERN = re.compile(r"\$\{([^}]*)\}")


def variable_tokens(value: str) -> list[str]:
    """Every ``${token}`` name in *value*, in order, duplicates included.

    The ``"${" not in value`` guard is not decoration: the retirement pass runs
    this over every stored field value in a project, and most of them hold no
    token at all.
    """
    if "${" not in value:
        return []
    return VARIABLE_TOKEN_PATTERN.findall(value)


class NameFormatError(ValueError):
    """An ``event_name_format`` names a key the row cannot supply.

    Authored by tripl with no driver text, so ``worker.tasks._errors.user_facing_error``
    surfaces it verbatim. Subclasses ``ValueError`` and lives in ``core`` so the
    import direction stays worker to core.
    """


def format_keys(fmt: str) -> list[str]:
    return NAME_FORMAT_PATTERN.findall(fmt)


def apply_name_format(fmt: str, values: dict[str, str]) -> tuple[str, list[str]]:
    """Substitute ``{key}`` placeholders; returns ``(name, missing_keys)``.

    Missing keys are left in place as literal ``{key}`` text so previews stay
    readable; callers decide whether missing keys are an error.
    """
    missing: list[str] = []

    def _substitute(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in values:
            return values[key]
        missing.append(key)
        return match.group(0)

    return NAME_FORMAT_PATTERN.sub(_substitute, fmt), missing


def resolve_dotted_keys(fmt: str, values_by_field: dict[str, str]) -> dict[str, str]:
    """Return ``values_by_field`` plus ``{col.path}`` keys walked out of JSON values.

    Walks dotted keys from JSON field strings and renders non-string values with
    ``format_json_path_value`` so API names match scan names. Missing paths and
    unparseable values (such as ``${var}`` templates) stay unresolved.
    """
    resolved = dict(values_by_field)
    for key in format_keys(fmt):
        if key in resolved or "." not in key:
            continue
        column, path = key.split(".", 1)
        raw = values_by_field.get(column)
        if raw is None:
            continue
        try:
            node: Any = json.loads(raw)
        except ValueError, TypeError:
            continue
        found = True
        for segment in path.split("."):
            if not isinstance(node, dict) or segment not in node:
                found = False
                break
            node = node[segment]
        if not found:
            continue
        # The scan renders a JSON path value with ``format_json_path_value``, so
        # the API must too: ``true``/``false``/``null`` and a container's JSON,
        # never Python's ``True`` or an unresolved key, or a hand-made event and
        # its scanned twin get two different identities. A string is already
        # decoded: a second pass would turn '1.10' into '1.1'.
        resolved[key] = node if isinstance(node, str) else format_json_path_value(node)
    return resolved
