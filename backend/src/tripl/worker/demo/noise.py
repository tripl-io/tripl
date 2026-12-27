"""Determinism helpers and anomaly detector settings for demo projects.

Observed traffic comes from the demo warehouse (:mod:`tripl.core.demo_warehouse`);
this module provides stable seed derivation for authored timestamps and the
detector thresholds configured on demo projects.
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
#: Open-signal window for demo projects. Needs two days instead of the 24-hour
#: default because a build scores up to 22-23h-old incidents (``pipeline._alert_split``)
#: and scheduled collections wait up to ``schedule.DEMO_COLLECTION_COOLDOWN_HOURS``,
#: which would otherwise close yesterday's signal before today's incident scores.
DEMO_RECENT_SIGNAL_WINDOW_HOURS = 48


def derive_seed(seed: int, key: str) -> int:
    """A stable 32-bit seed from the scenario seed and a semantic key.

    SHA-256 rather than ``hash`` so the value does not depend on PYTHONHASHSEED;
    ``key`` is a semantic label (an event name), never a random id.
    """
    digest = hashlib.sha256(f"{seed}:{key}".encode()).digest()
    return int.from_bytes(digest[:4], "big")
