from unittest import TestCase

from .report import compare, replay_report


class ReportTests(TestCase):
    def test_strata(self) -> None:
        labels = ["expected", "tracking_bug", "real_issue", "false_positive", "real_issue"]
        r = compare(labels, [True, False, True, True, False], [False, True, True, True, False])
        self.assertEqual(r["candidate"]["precision"], 2 / 3)
        self.assertEqual(r["candidate"]["recall"], 2 / 3)
        self.assertEqual(r["delta"]["recall"], 1 / 3)
        self.assertEqual(r["classes"]["expected"]["candidate"]["recall"], 1)
        self.assertEqual(r["classes"]["real_issue"]["candidate"]["precision"], 0.5)
        self.assertEqual(r["classes"]["tracking_bug"]["baseline"]["support"], 1)

    def test_no_alerts(self) -> None:
        r = compare(["normal"], [False], [True])
        self.assertIsNone(r["baseline"]["precision"])
        self.assertIsNone(r["delta"]["precision"])
        self.assertIsNone(r["candidate"]["recall"])
        self.assertEqual(r["candidate"]["fp"], 1)

    def test_mismatch(self) -> None:
        with self.assertRaises(ValueError):
            compare(["normal"], [], [True])

    def test_replay(self) -> None:
        r = replay_report(
            dict(
                candidate_head=4,
                baseline_head=3,
                candidate_flips=1,
                baseline_flips=3,
                alert_then_fold=2,
                new_head=3,
                lost_head=2,
            )
        )
        self.assertEqual(r["delta"], {"head": 1, "flips": -2})
        self.assertEqual(r["alert_then_fold"], 2)
        self.assertEqual(r["coverage"], "supplied_series_only")
