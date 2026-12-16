import unittest
from datetime import UTC, datetime
from time import monotonic

from .cases import Case
from .runner import commit, predict


class RunnerTests(unittest.TestCase):
    def test_compare_committed_detector(self) -> None:
        case = Case(
            datetime(2025, 1, 1, tzinfo=UTC),
            3600,
            (100.0,) * 20 + (1000.0, 100.0),
            {19: "normal", 20: "anomaly"},
        )
        self.assertEqual(predict(commit("HEAD"), [case], monotonic() + 60), [False, True])

    def test_timeout(self) -> None:
        with self.assertRaises(TimeoutError):
            predict(commit("HEAD"), [], monotonic() - 1)

    def test_bad_ref(self) -> None:
        with self.assertRaises(ValueError):
            commit("--help")

    def test_interval_history_and_no_future(self) -> None:
        from unittest.mock import Mock

        from .worker import scan

        detector = Mock()
        detector.SeriesPoint.side_effect = lambda bucket, count: Mock(bucket=bucket, count=count)
        detector.detect_anomalies.return_value.anomalies = []
        detector.required_history_buckets.return_value = 2016
        scan(detector, "2025-01-01T00:00:00Z", 900, list(range(2100)), [2070], False)
        points = detector.detect_anomalies.call_args.args[0]
        self.assertEqual(len(points), 2046)
        self.assertEqual(points[-1].count, 2070)

    def test_public_alerts_credit_newly_visible_anchors_once(self) -> None:
        from unittest.mock import Mock

        from .worker import scan

        detector = Mock()
        detector.required_history_buckets.return_value = 1
        detector.SeriesPoint.side_effect = lambda bucket, count: Mock(bucket=bucket)
        row = Mock(bucket=datetime(2025, 1, 1, 7, tzinfo=UTC))
        detector.detect_anomalies.side_effect = [
            Mock(anomalies=x) for x in [[], [row], [row], [], [row]]
        ]
        hits = scan(
            detector, "2025-01-01T00:00:00Z", 3600, [1.0] * 12, list(range(7, 12)), False, True
        )
        self.assertEqual(hits, [False, True, False, False, False])
