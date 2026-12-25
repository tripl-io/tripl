"""What the demo warehouse model draws for an hour, without building its rows."""

from __future__ import annotations

import random
from datetime import datetime

from tripl.core.demo_warehouse import roster, rows, traffic


def hour_counts(hour_start: datetime) -> dict[tuple[str, str], int]:
    """Rows drawn per ``(event name, platform)`` in the hour, BEFORE version effects.

    A release regression then drops some rows of its event (see ``rows.events_for_hour``);
    for every other event this is exactly its row count.
    """
    index = rows.epoch_hour(hour_start)
    counts: dict[tuple[str, str], int] = {}
    for event in roster.live_events():
        for platform, lam in traffic.platform_rates(event, hour_start).items():
            rng = random.Random(rows._seed("count", index, event.name, platform))
            counts[(event.name, platform)] = rows.draw_count(rng, lam)
    for unplanned in roster.unplanned_events():
        for platform, lam in rows._unplanned_rates(unplanned, hour_start).items():
            rng = random.Random(rows._seed("count", index, unplanned.name, platform))
            counts[(unplanned.name, platform)] = rows.draw_count(rng, lam)
    return counts
