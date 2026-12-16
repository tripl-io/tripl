from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from .independent import FAULTS, PROFILES, THRESHOLDS, H, W, bikes, change, score, synthetic


class IndependentTests(TestCase):
    def test_seed_and_fault_boundaries(self) -> None:
        for profile in PROFILES:
            task = synthetic(profile, 1)
            self.assertEqual(task, synthetic(profile, 1))
            self.assertNotEqual(task[2], synthetic(profile, 2)[2])
            xs = task[2]
            self.assertEqual(len(xs), H + W + 2)
            for factors in FAULTS.values():
                ys = change(xs, factors)
                self.assertEqual(xs[:H], ys[:H])
                self.assertEqual(xs[H + len(factors) :], ys[H + len(factors) :])
        self.assertEqual(change(xs, FAULTS["outage"])[H : H + 6], (0.0,) * 6)

    def test_score_paired(self) -> None:
        name, start, xs, mec = synthetic("flat", 1)
        result = score((name, start, (400.0,) * len(xs), mec), False)
        for model in THRESHOLDS:
            self.assertEqual(result["original"][model], [])
            self.assertEqual(result["spike"][model], [0])
        self.assertIsNone(score((name, start, (0.0,) * len(xs), mec), False)["rise"])

    def test_input_hash(self) -> None:
        with TemporaryDirectory() as d:
            p = Path(d) / "bikes.zip"
            p.write_bytes(b"other")
            with self.assertRaises(ValueError):
                bikes(p)
