from datetime import UTC, datetime
from unittest import TestCase

from .cases import Case
from .grid import aggregate, partition


class GridTests(TestCase):
    def test_partial_edges_and_remap(self) -> None:
        raw = Case(datetime(2025, 1, 1, 0, 5, tzinfo=UTC), 300, tuple(range(110)), {105: "anomaly"})
        case = aggregate(raw, 3600, False)
        self.assertEqual(case.start.hour, 1)
        self.assertEqual(case.values[0], sum(range(11, 23)))
        self.assertEqual(case.labels, {7: "anomaly"})
        self.assertEqual(aggregate(raw, 3600, True).values[0], 16.5)

    def test_frozen_split(self) -> None:
        self.assertEqual(partition("artificialWithAnomaly/art_daily_flatmiddle.csv"), "dev")
        self.assertEqual(partition("realAWSCloudwatch/ec2_cpu_utilization_24ae8d.csv"), "dev")
        self.assertEqual(partition("realKnownCause/nyc_taxi.csv"), "holdout")

    def test_delay_to_bucket_close(self) -> None:
        from .episodes import episodes

        raw = Case(datetime(2025, 1, 1, tzinfo=UTC), 300, (1.0,) * 120, {91: "anomaly"})
        case = aggregate(raw, 3600, True)
        score = episodes([case], [True, False, False])
        self.assertEqual(score["median_delay_minutes"], 25)
        self.assertEqual(score["median_bucket_lag_minutes"], 0)

    def test_bad_grid_and_censored_labels(self) -> None:
        raw = Case(datetime(2025, 1, 1, tzinfo=UTC), 300, (1.0,) * 120, {1: "anomaly"})
        for seconds in (300, 3600):
            with self.assertRaises(ValueError):
                aggregate(raw, seconds, True)
