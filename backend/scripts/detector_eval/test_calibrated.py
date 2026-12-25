from dataclasses import replace
from unittest import TestCase

from .alternatives import predict
from .calibrated import MODELS, detect, residuals
from .test_alternatives import sample


class CalibratedTests(TestCase):
    def test_fixed_references_and_prefix(self) -> None:
        case = sample([float(90 + i % 24) for i in range(190)] + [300.0, 0.0, 0.0, 50.0, 50.0])
        ps = list(residuals(case, 0))
        expected = predict(case, 0)
        for k in MODELS:
            if k != "hybrid":
                self.assertEqual(detect(ps, k, 4), expected[k])
            prefix = sample(list(case.values[:-3]))
            self.assertEqual(detect(ps, k, 4)[:-3], detect(list(residuals(prefix, 0)), k, 4))

    def test_outage_policy(self) -> None:
        case = sample([10.0] * 170 + [0.0, 0.0, 0.0])
        for fractional, mec, hit in [(False, 0, True), (True, 0, False), (False, 50, False)]:
            ps = list(residuals(replace(case, fractional=fractional), mec))
            self.assertEqual(detect(ps, "hybrid", 1000), [False, False, False, hit, False])

    def test_guardrails(self) -> None:
        case = sample([100.0] * 170 + [500.0, 100.0])
        ps = list(residuals(case, 0))
        for model, threshold in [("unknown", 1.0), ("hybrid", 0.0), ("rolling_z", -1.0)]:
            with self.assertRaises(ValueError):
                detect(ps, model, threshold)
        with self.assertRaises(ValueError):
            list(residuals(replace(case, seconds=60), 0))
