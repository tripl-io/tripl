from datetime import UTC, datetime
from unittest import TestCase
from unittest.mock import Mock

from .cases import Case
from .hourly import burden
from .public import benchmark, combine
from .worker import scan


class HourlyTests(TestCase):
    def test_trend_first_appearance(self) -> None:
        d = Mock()
        d.required_history_buckets.return_value = 1
        d.SeriesPoint.side_effect = lambda bucket, count: Mock(bucket=bucket)
        row = Mock(bucket=datetime(2026, 1, 1, 7, tzinfo=UTC), kind="trend")
        d.detect_anomalies.side_effect = [Mock(anomalies=x) for x in [[], [row], [row]]]
        trends: list[bool] = []
        alerts = scan(d, "2026-01-01T00:00:00Z", 3600, [1.0] * 10, [7, 8, 9], False, True, trends)
        self.assertEqual(trends, [False, True, False])
        self.assertEqual(trends, alerts)
        c = Case(
            datetime(2026, 1, 1, tzinfo=UTC),
            3600,
            (1.0,) * 10,
            {7: "anomaly", 8: "normal", 9: "normal"},
        )
        group = benchmark([c], alerts, alerts, trends)["all"]
        self.assertEqual(group["mad_plus_trend"]["incidents"]["tp"], 1)
        self.assertEqual(group["mad_plus_trend"]["incidents"]["median_delay_minutes"], 60)

    def test_burden_does_not_merge_series_or_treat_unlabelled_as_false(self) -> None:
        row = dict(
            hours=4,
            start_index=20,
            heads=dict(tripl=[20], seasonal_mad=[20, 21, 23], weekly_mad=[]),
            first_seen=[20, 22],
            trend_seen=[22],
            flips=1,
            alert_then_fold=0,
        )
        result = burden([row, row])
        self.assertEqual(result["seasonal_mad"]["episodes"], 4)
        self.assertEqual(result["mad_plus_trend"]["episodes"], 2)
        self.assertEqual(result["seasonal_mad"]["shared_hours"], 2)
        self.assertEqual(result["hours"], 8)
        self.assertNotIn("precision", result)
        with self.assertRaises(ValueError):
            combine([True], [])
