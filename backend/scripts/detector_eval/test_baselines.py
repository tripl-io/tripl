from datetime import UTC, datetime
from unittest import TestCase

from .baselines import baselines
from .cases import Case

START = datetime(2026, 1, 1, tzinfo=UTC)


class BaselineTests(TestCase):
    def test_only_sorted_targets_across_cases_without_future_leakage(self) -> None:
        first = Case(START, 3600, (100.0,) * 14 + (200.0,), {14: "normal", 10: "anomaly"})
        second = Case(START, 3600, (0.0,) * 7 + (4.0, 1e15), {7: "normal"})
        self.assertEqual(
            baselines([first, second]),
            {
                "rolling_z": [False, True, True],
                "seasonal_mad": [False, True, True],
                "weekly_mad": [False, True, True],
            },
        )

    def test_rolling_window_excludes_old_outlier_and_requires_seven_points(self) -> None:
        values = (10000.0,) + (100.0,) * 14 + (140.0,)
        case = Case(START, 3600, values, {6: "normal", 15: "normal"})
        self.assertEqual(baselines([case])["rolling_z"], [False, True])

    def test_floor_for_constant_small_metrics_differs_from_count_floor(self) -> None:
        values = (0.5,) * 14 + (0.51, 0.6)
        targets = {14: "normal", 15: "normal"}
        cases = [Case(START, 3600, values, targets, fractional) for fractional in (True, False)]
        for alerts in baselines(cases).values():
            self.assertEqual(alerts, [False, True, False, False])

    def test_rolling_variance_suppresses_typical_spread(self) -> None:
        case = Case(START, 3600, (50.0, 150.0) * 7 + (200.0,), {14: "normal"})
        self.assertEqual(baselines([case])["rolling_z"], [False])

    def test_daily_pattern_and_fallback_for_less_than_three_days(self) -> None:
        values = ((1000.0,) + (100.0,) * 95) * 4 + (0.0,)
        case = Case(START, 900, values, {192: "normal", 288: "normal", 384: "anomaly"})
        results = baselines([case])
        self.assertEqual(results["rolling_z"], [True, True, True])
        self.assertEqual(results["seasonal_mad"], [True, False, True])

    def test_mad_ignores_outlier_and_uses_only_last_seven_days(self) -> None:
        previous = (500.0,) * 8 + (100.0,) * 6 + (10000.0,)
        case = Case(START, 86400, previous + (500.0,), {15: "anomaly"})
        self.assertEqual(baselines([case])["seasonal_mad"], [True])

    def test_mad_uses_robust_spread(self) -> None:
        case = Case(START, 86400, (80.0, 100.0, 120.0) * 2 + (100.0, 200.0), {7: "normal"})
        self.assertEqual(baselines([case])["seasonal_mad"], [False])

    def test_non_divisor_of_day_falls_back_to_rolling(self) -> None:
        case = Case(START, 3700, (100.0,) * 100 + (0.0,), {100: "normal"})
        self.assertEqual(baselines([case])["seasonal_mad"], [True])
