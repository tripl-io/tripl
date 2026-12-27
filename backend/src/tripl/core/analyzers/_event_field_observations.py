"""Persist per-field observed value distributions when breakdown rows disagree.

For each ``(event, field)`` observed in a run:
- Multiple distinct values: replace the ``EventFieldObservation`` row with this run's tally.
- Exactly one value: delete any existing row because the field no longer varies.
- Not observed this run (archived or past ``max_events``): leave the row untouched.

Never sum counts across runs because scan windows overlap; each row records only
the last run that observed it (``observed_at``, ``scan_config_id``).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.models.event_field_observation import EventFieldObservation

#: Values kept per row — the same budget as a variable's value samples.
OBSERVED_VALUE_LIMIT = 20
#: A stored value is cut to this many characters; the field values it mirrors
#: are free text and one runaway string must not bloat the JSON.
OBSERVED_VALUE_MAX_LENGTH = 255

#: Mapping of ``(event_identity, column)`` to ``{value: summed_row_count}``;
#: a value becomes ``None`` if any row carrying it lacked a count.
ValuesSeen = dict[tuple[str, str], dict[str, int | None]]


def tally_value(
    values_seen: ValuesSeen, key: tuple[str, str], value: str, row_count: int | None
) -> None:
    """Add one breakdown row's ``value`` to the run's tally for ``key``.

    An unknown count poisons the value's sum rather than reading as zero: a
    share computed from a partial sum would be confidently wrong.
    """
    counts = values_seen.setdefault(key, {})
    if value not in counts:
        counts[value] = row_count
        return
    current = counts[value]
    counts[value] = None if current is None or row_count is None else current + row_count


def build_distribution(
    counts: Mapping[str, int | None], *, limit: int = OBSERVED_VALUE_LIMIT
) -> tuple[list[dict[str, Any]], int, int | None]:
    """Return ``(values, distinct_count, total_count)`` for one field's tally.

    ``values`` keeps up to ``limit`` entries ordered busiest first (unknown counts
    last, tie-broken by value). ``distinct_count`` and ``total_count`` cover the
    full tally; ``total_count`` is ``None`` if any count is unknown.
    """
    ordered = sorted(
        counts.items(),
        key=lambda item: (item[1] is None, -(item[1] or 0), item[0]),
    )
    values = [
        {"value": value[:OBSERVED_VALUE_MAX_LENGTH], "count": count}
        for value, count in ordered[:limit]
    ]
    known = [count for count in counts.values() if count is not None]
    total = sum(known) if len(known) == len(counts) else None
    return values, len(counts), total


def record_field_observations(
    session: Session,
    *,
    project_id: uuid.UUID,
    scan_config_id: uuid.UUID | None,
    observed_fields: Mapping[uuid.UUID, Mapping[uuid.UUID, tuple[str, str]]],
    values_seen: ValuesSeen,
) -> None:
    """Replace or delete the observation of every ``(event, field)`` this run observed.

    ``observed_fields`` maps ``event_id`` to ``{field_definition_id: values_seen_key}``.
    Include only events written in this run so archived events keep prior rows.
    """
    if not observed_fields:
        return
    existing = {
        (row.event_id, row.field_definition_id): row
        for row in session.execute(
            select(EventFieldObservation).where(
                EventFieldObservation.event_id.in_(list(observed_fields))
            )
        ).scalars()
    }
    observed_at = datetime.now(UTC)
    for event_id, fields in observed_fields.items():
        for fd_id, key in fields.items():
            counts = values_seen.get(key, {})
            row = existing.get((event_id, fd_id))
            if len(counts) <= 1:
                if row is not None:
                    session.delete(row)
                continue
            values, distinct_count, total_count = build_distribution(counts)
            if row is None:
                row = EventFieldObservation(
                    id=uuid.uuid4(),
                    project_id=project_id,
                    event_id=event_id,
                    field_definition_id=fd_id,
                )
                session.add(row)
            row.scan_config_id = scan_config_id
            row.values = values
            row.distinct_count = distinct_count
            row.total_count = total_count
            row.observed_at = observed_at
