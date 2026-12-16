from unittest import TestCase

from .sensitivity import evaluate, noise_bands


class SensitivityTests(TestCase):
    def test_pooled_variance_does_not_inflate_stable_or_missing_history(self) -> None:
        for value in (0.0, 100.0):
            self.assertEqual(noise_bands((value,) * 600, 550, 100.0, 5.0, 50), (5.0, 5.0))

    def test_paired_counts_include_lost_and_new_responses(self) -> None:
        report = evaluate(2000, 2)
        for group in report.values():
            for counts in group.values():
                for model in ("pooled", "supported", "deficit"):
                    self.assertEqual(
                        counts[model],
                        counts["phase"] - counts[model + "_lost"] + counts[model + "_gained"],
                    )
                    self.assertLessEqual(counts[model], 2)
        self.assertEqual(report["weekly"]["control"]["deficit"], 0)
