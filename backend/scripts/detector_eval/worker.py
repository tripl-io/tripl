"""Private subprocess entry point. Input contains target indices, never verdicts."""

import json
import sys
from datetime import datetime, timedelta
from importlib import import_module
from pathlib import Path
from typing import Any


def scan(
    detector: Any,
    start: str,
    seconds: int,
    values: list[float],
    targets: list[int],
    fractional: bool,
    first_seen: bool = False,
    trend_hits: list[bool] | None = None,
) -> list[bool]:
    step = timedelta(seconds=seconds)
    origin = datetime.fromisoformat(start)
    points = [detector.SeriesPoint(origin + i * step, value) for i, value in enumerate(values)]
    settings = detector.AnomalyDetectionSettings(14, 7, 4.0, 0)
    lookback = 30 + detector.required_history_buckets(step, settings)
    alerts = []
    seen: set[datetime] = set()
    seen_trends: set[datetime] = set()
    for i in targets:
        bucket = points[i].bucket
        end = bucket + step
        result = detector.detect_anomalies(
            points[max(0, i + 1 - lookback) : i + 1],
            interval=step,
            evaluation_start=end - 30 * step,
            evaluation_end=end,
            settings=settings,
            fill_gaps=not fractional,
            settling_buckets=0,
        )
        anchors = {row.bucket for row in result.anomalies}
        if trend_hits is not None:
            trends = {row.bucket for row in result.anomalies if row.kind == "trend"}
            trend_hits.append(bool(trends - seen_trends))
            seen_trends.update(trends)
        if first_seen:
            alerts.append(bool(anchors - seen))
            seen.update(anchors)
        else:
            alerts.append(bucket in anchors)
    return alerts


if __name__ == "__main__":
    src = Path.cwd() / "backend/src"
    sys.path.insert(0, str(src))
    anomaly_detector = import_module("tripl.core.analyzers.anomaly_detector")

    origin = anomaly_detector.__file__
    if not origin or not Path(origin).is_relative_to(src):
        raise RuntimeError("detector did not load from requested commit")
    json.dump(
        [hit for case in json.load(sys.stdin) for hit in scan(anomaly_detector, *case)], sys.stdout
    )
