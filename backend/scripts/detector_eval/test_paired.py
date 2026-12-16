from datetime import UTC, datetime
from unittest import TestCase

from .cases import Case
from .public import benchmark

START = datetime(2026, 1, 1, tzinfo=UTC)


class PairedTests(TestCase):
    def test_equal_totals_different_incidents(self) -> None:
        case = Case(START, 3600, (1.0,) * 10, {7: "anomaly", 8: "normal", 9: "anomaly"})
        a = [True, False, False, False, False, True]
        b = [False, False, True, True, False, False]
        pairs = benchmark([case, case], a, b)["all"]["paired"]["candidate"]
        self.assertEqual(pairs["shared"], 0)
        self.assertEqual(pairs["baseline_only"], 2)
        self.assertEqual(pairs["model_only"], 2)
        self.assertEqual(
            pairs["disagreements"][0], {"series_index": 0, "bucket_index": 7, "only": "baseline"}
        )
        self.assertIsNone(pairs["median_delta_minutes"])

    def test_pair_by_label_not_alert_time(self) -> None:
        case = Case(START, 3600, (1.0,) * 10, {7: "anomaly", 8: "normal", 9: "anomaly"})
        pairs = benchmark([case], [True, False, False], [False, True, False])["all"]["paired"][
            "candidate"
        ]
        self.assertEqual(pairs["shared"], 1)
        self.assertEqual(pairs["neither"], 1)
        self.assertEqual(pairs["disagreements"], [])
        self.assertEqual(pairs["median_delta_minutes"], 60)

    def test_weekly_variant_preserves_weekend_seasonality(self) -> None:
        values = ((1000.0,) * 20 + (100.0,) * 8) * 4
        case = Case(START, 21600, values, {104: "normal", 105: "normal"})
        group = benchmark([case], [False] * 2, [False] * 2)["all"]
        self.assertGreater(group["seasonal_mad"]["points"]["fp"], 0)
        self.assertEqual(group["weekly_mad"]["points"]["fp"], 0)
