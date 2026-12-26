"""Shared determinism and detector constants for the demo builders.

Recipe 5 seeds no traffic of its own: every observed number comes from tripl's
pipeline reading the demo warehouse (:mod:`tripl.core.demo_warehouse`). What is
left here is what the AUTHORED half of the recipe still needs — a stable seed
derivation for the few authored timestamps (first-seen stagger, back-dated
history) and the detector thresholds a demo project carries.
"""

from __future__ import annotations

import hashlib

from tripl.core.analyzers.anomaly_detector import AnomalyDetectionSettings

#: The detector settings a demo project carries (``ProjectAnomalySettings``).
#: Quieter thresholds than a real project's defaults: the demo warehouse's
#: hourly volumes are modest, and its incidents are sized for these values
#: (``core.demo_warehouse.calendar``). Settling 0: the writer completes every
#: hour before a collection reads it.
DEMO_ANOMALY_SETTINGS = AnomalyDetectionSettings(
    baseline_window_buckets=14,
    min_history_buckets=7,
    sigma_threshold=3.0,
    min_expected_count=10,
)
DEMO_INGESTION_SETTLING_MINUTES = 0
#: How long a demo's signal stays open. A build scores up to the earliest
#: incident hour at most 22 hours old, or a 23-hour-old one when there is none
#: (``pipeline._alert_split``), and later hours wait for the next scheduled
#: collection, up to
#: ``schedule.DEMO_COLLECTION_COOLDOWN_HOURS`` away. Under the 24-hour default,
#: that signal closes at 13:00, 14:00 or 15:00 UTC the next day, before today's
#: incident is scored. Two days keep it open until well after. A demo paused
#: for two days, or one with ``DEMO_RUNTIME_ENABLED=false``, can still run out
#: of open signals until its next collection.
DEMO_RECENT_SIGNAL_WINDOW_HOURS = 48


def derive_seed(seed: int, key: str) -> int:
    """A stable 32-bit seed from the scenario seed and a semantic key.

    SHA-256 rather than ``hash`` so the value does not depend on PYTHONHASHSEED;
    ``key`` is a semantic label (an event name), never a random id.
    """
    digest = hashlib.sha256(f"{seed}:{key}".encode()).digest()
    return int.from_bytes(digest[:4], "big")
