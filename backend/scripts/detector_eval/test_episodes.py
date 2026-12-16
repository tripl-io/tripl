from datetime import UTC, datetime
from unittest import TestCase

from .cases import Case
from .episodes import episodes


def _case(pattern: str, step: int = 900) -> Case:
    labels = {i: "anomaly" if c == "A" else "normal" for i, c in enumerate(pattern, 7)}
    return Case(datetime(2026, 1, 1, tzinfo=UTC), step, (1.0,) * (len(pattern) + 7), labels)


def _alerts(pattern: str) -> list[bool]:
    return [c == "!" for c in pattern]


class EpisodeTests(TestCase):
    def test_onsets_only_no_credit_for_early_or_repeat(self) -> None:
        score = episodes([_case(".A......")], _alerts("!!!.!.!."))
        self.assertEqual(score["tp"], 1)
        self.assertEqual(score["fp"], 2)
        self.assertEqual(score["precision"], 1 / 3)
        self.assertEqual(score["recall"], 1)
        self.assertEqual(score["median_delay_minutes"], 45)
        self.assertEqual(score["false_alerts_per_series_week"], 168)
        self.assertEqual(score["truncated_windows"], 0)

    def test_oldest_first_one_to_one_inclusive_cutoff(self) -> None:
        score = episodes([_case("A.A.....")], _alerts("....!.!."))
        self.assertEqual(score["tp"], 2)
        self.assertEqual(score["median_delay_minutes"], 60)
        single = episodes([_case("A.A.....")], _alerts("....!..."))
        self.assertEqual(single["fn"], 1)
        self.assertEqual(single["recall"], 0.5)

    def test_late_alert_is_a_miss(self) -> None:
        score = episodes([_case("A.....")], _alerts(".....!"))
        self.assertEqual(score["fn"], 1)
        self.assertEqual(score["fp"], 1)
        self.assertIsNone(score["median_delay_minutes"])

    def test_boundaries_and_mixed_exposure(self) -> None:
        cases = [_case(".A"), _case("..", 3600), _case("A.", 1800)]
        result = episodes(cases, _alerts(".!!!.!"))
        self.assertEqual(result["tp"], 2)
        self.assertEqual(result["fp"], 1)
        self.assertEqual(result["median_delay_minutes"], 15)
        self.assertEqual(result["series_weeks"], 3.5 / 168)
        self.assertEqual(result["false_alerts_per_series_week"], 48)
        self.assertEqual(result["truncated_windows"], 2)
        missing = episodes([_case(".A"), _case("..")], _alerts("..!."))
        self.assertEqual(missing["tp"], 0)
        self.assertEqual(missing["fn"], 1)

    def test_null_ratios(self) -> None:
        score = episodes([_case("..")], [False, False])
        self.assertIsNone(score["precision"])
        self.assertIsNone(score["recall"])
        self.assertEqual(score["false_alerts_per_series_week"], 0)
        self.assertIsNone(episodes([], [])["false_alerts_per_series_week"])

    def test_requires_matching_dense_public_labels(self) -> None:
        for alerts in ([], [True, True]):
            with self.assertRaises(ValueError):
                episodes([_case(".")], alerts)
        for labels in ({0: "normal", 2: "anomaly"}, {0: "expected"}):
            with self.assertRaises(ValueError):
                episodes([Case(datetime.now(UTC), 900, (1.0,) * 3, labels)], [False] * len(labels))

    def test_six_hour_final_bucket_has_full_opportunity(self) -> None:
        self.assertEqual(episodes([_case("A", 21600)], [True])["truncated_windows"], 0)
