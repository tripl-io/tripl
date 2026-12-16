import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest import TestCase
from unittest.mock import Mock

from .archive_replay import archive_replay

START = datetime(2026, 1, 1, tzinfo=UTC)
H = timedelta(hours=1)


def data(counts: list[float]) -> dict[str, Any]:
    return {"start": START.isoformat(), "count": counts}


def fake() -> SimpleNamespace:
    return SimpleNamespace(
        SeriesPoint=lambda bucket, count: SimpleNamespace(bucket=bucket, count=count),
        AnomalyDetectionSettings=Mock(),
        detect_anomalies=Mock(return_value=SimpleNamespace(anomalies=[])),
        _explained_by_shift=lambda row, size, settings: size,
    )


class ArchiveReplayTests(TestCase):
    def test_exact_windows_seed_and_fold(self) -> None:
        detector = fake()
        old = SimpleNamespace(bucket=START + 596 * H, kind="trend")
        hit = SimpleNamespace(bucket=START + 597 * H, kind="phase")
        trend = SimpleNamespace(bucket=START + 598 * H, kind="trend")

        def detect(points: list[Any], **kwargs: Any) -> Any:
            end = (kwargs["evaluation_end"] - START) // H
            self.assertEqual(len(points), 534)
            self.assertEqual(points[-1].bucket, START + (end - 1) * H)
            self.assertEqual(kwargs["evaluation_start"], START + (end - 30) * H)
            self.assertEqual(kwargs["settling_buckets"], 2)
            if end >= 600:
                detector._explained_by_shift(hit, end == 601, None)
            return SimpleNamespace(
                anomalies={599: [old], 600: [old, hit], 601: [trend], 602: [hit]}[end]
            )

        detector.detect_anomalies.side_effect = detect
        original = detector._explained_by_shift
        result = archive_replay(data([100.0] * 602), 50, detector, 3)
        self.assertIs(detector._explained_by_shift, original)
        self.assertEqual(result["hours"], 3)
        self.assertEqual(result["start_index"], 597)
        self.assertEqual(result["heads"]["tripl"], [597])
        self.assertEqual(result["first_seen"], [597, 598])
        self.assertEqual(result["trend_seen"], [598])
        self.assertEqual(result["flips"], 1)
        self.assertEqual(result["alert_then_fold"], 1)
        self.assertNotIn("count", json.dumps(result))

    def test_volume_gate_and_no_unsettled_values(self) -> None:
        for center, mec, expected in [(49.0, 50, []), (50.0, 50, [597]), (49.0, 0, [597])]:
            result = archive_replay(
                data([center] * 597 + [5000.0, 9000.0, 10000.0]), mec, fake(), 1
            )
            for key in ("seasonal_mad", "weekly_mad"):
                self.assertEqual(result["heads"][key], expected)

    def test_short_history(self) -> None:
        detector = fake()
        self.assertEqual(archive_replay(data([0.0] * 191), 0, detector)["hours"], 0)
        detector.detect_anomalies.assert_not_called()
        self.assertEqual(archive_replay(data([0.0] * 192), 0, detector)["hours"], 1)

    def test_error_restores_hook(self) -> None:
        detector = fake()
        original = detector._explained_by_shift
        detector.detect_anomalies.side_effect = RuntimeError("boom")
        with self.assertRaises(RuntimeError):
            archive_replay(data([0.0] * 192), 50, detector)
        self.assertIs(detector._explained_by_shift, original)

    def test_invalid_inputs(self) -> None:
        for values, mec, draws in [([-1.0], 0, 1), ([1.0], -1, 1), ([1.0], 0, 0)]:
            with self.assertRaises(ValueError):
                archive_replay(data(values), mec, fake(), draws)
